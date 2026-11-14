"""Move the self-hosted APK's save on and off the device.

The packaged Android build keeps its save in app-private storage, where none of
the workstation commands in `liminal_gate.account_state` can reach it: the app is
not debuggable, so `run-as` is unavailable, and `adb backup` stopped carrying app
data for release packages after Android 11.  The embedded server is already
listening on device loopback, so these commands drive its operator save routes
over an `adb forward` instead.

Export first, then treat everything else as reversible.  `export` is the only
command here that cannot lose anything.
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import subprocess
import time
from typing import Any
import urllib.error
import urllib.request

from liminal_gate import tester_setup, toolchain
from liminal_gate.account_state import AccountStateError, read_document
from liminal_gate.bootstrap_server import migrate_account
from liminal_gate.on_device_setup import (
    DEFAULT_APK, DEFAULT_DATA, DEFAULT_HOST_SOURCE, DEFAULT_RESOURCES, LOOPBACK_PORT,
    OnDeviceSetupError, launch_apk, prepare_on_device_apk, validate_device,
)
from liminal_gate.save_validation import validate_document

STATE_ROUTE = "/local/state"
HEALTH_ROUTE = "/healthz"
BACKUP_DIRECTORY = "on-device-state"
# The app takes a moment to bind loopback after a launch, and the whole point of
# an import is that it happens around a restart.
READY_TIMEOUT_SECONDS = 60.0
READY_POLL_SECONDS = 0.5
REQUEST_TIMEOUT_SECONDS = 30.0


class OnDeviceStateError(RuntimeError):
    """The on-device save could not be read, replaced, or verified."""


class StateRouteUnavailable(OnDeviceStateError):
    """The installed build has no save-transfer route.

    Every build made before that route existed is in this state, including the
    one an operator must replace in order to get a build that has it.  `update`
    therefore has to be able to proceed past this, which is why it is a distinct
    type rather than a message.
    """


def _request(port: int, route: str, payload: bytes | None = None) -> dict[str, Any]:
    url = f"http://127.0.0.1:{port}{route}"
    request = urllib.request.Request(url, data=payload, method="POST" if payload is not None else "GET")
    if payload is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            body = response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace").strip()
        if route == STATE_ROUTE and error.code in {404, 501}:
            raise StateRouteUnavailable(
                "the installed build has no save-transfer route, so its save cannot be reached. "
                "Builds made before this route existed are in that state."
            ) from error
        if route == STATE_ROUTE and error.code == 413:
            # The installed build sized this route against one client mutation
            # rather than against a whole save, so a played save is too large
            # for it to accept. Only the receiving device's build matters, and
            # saying so is the difference between a dead end and a next step.
            raise OnDeviceStateError(
                "the installed build refuses a save this size: it predates the import ceiling being "
                "sized for a whole save rather than for one client request. Rebuild and reinstall on "
                "*this* device from a current revision, then import again. The file is fine and the "
                "device's own save is untouched."
            ) from error
        raise OnDeviceStateError(f"the app refused {route}: HTTP {error.code} {detail}") from error
    except (urllib.error.URLError, OSError) as error:
        raise OnDeviceStateError(
            f"could not reach the embedded server on {route}; open the app and wait for the game to appear ({error})"
        ) from error
    try:
        document = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise OnDeviceStateError(f"the app answered {route} with data that is not JSON") from error
    if not isinstance(document, dict):
        raise OnDeviceStateError(f"the app answered {route} with an unexpected document")
    return document


def wait_for_health(port: int, timeout: float = READY_TIMEOUT_SECONDS) -> str:
    """Block until the embedded server answers, returning its build ID.

    Every command here confirms the health route first: a forward that reaches
    *something* is not evidence that it reached this app, and reading or
    replacing a save on the strength of an unidentified listener is exactly the
    mistake worth spending one request to avoid.
    """
    deadline = time.monotonic() + timeout
    last: OnDeviceStateError | None = None
    while True:
        try:
            document = _request(port, HEALTH_ROUTE)
        except OnDeviceStateError as error:
            last = error
            if time.monotonic() >= deadline:
                raise OnDeviceStateError(
                    f"the embedded server did not answer within {timeout:.0f}s. Open the app on the "
                    f"device and wait for the game to appear, then rerun. ({last})"
                ) from last
            time.sleep(READY_POLL_SECONDS)
            continue
        if document.get("service") != "project-liminal-gate" or document.get("status") != "ok":
            raise OnDeviceStateError(f"{HEALTH_ROUTE} answered, but not as this project's server: {document}")
        build_id = document.get("build_id")
        if not isinstance(build_id, str) or not build_id:
            raise OnDeviceStateError(f"{HEALTH_ROUTE} did not report a build ID")
        return build_id


def fetch_state(port: int) -> dict[str, Any]:
    document = _request(port, STATE_ROUTE)
    if not isinstance(document.get("accounts"), dict):
        raise OnDeviceStateError(
            f"the app answered {STATE_ROUTE} without a save. This build predates on-device save "
            f"transfer; rebuild and reinstall it before exporting."
        )
    return document


def push_state(port: int, document: dict[str, Any]) -> str | None:
    payload = (json.dumps(document, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
    result = _request(port, STATE_ROUTE, payload)
    if result.get("status") != "imported":
        raise OnDeviceStateError(f"the app did not confirm the import: {result}")
    active = result.get("active_account_id")
    return active if isinstance(active, str) else None


def describe(document: dict[str, Any]) -> str:
    accounts = document.get("accounts", {})
    active = document.get("active_account_id")
    return f"{len(accounts)} account(s), active {active or 'none'}"


#: The two `userdata` fields whose movement across a transfer is the server's
#: own bookkeeping rather than lost progress. `refillStartTime` is the stamina
#: meter's fill origin, which the server rebases when it loads a save and pins
#: outright when the stamina policy is off; `lastupdate` is a wire echo it
#: rewrites on every settlement. Everything else in `userdata` is a player's
#: progress and has to survive a transfer unchanged.
EPHEMERAL_USERDATA_FIELDS = frozenset({"refillStartTime", "lastupdate"})


def _comparable(value: Any) -> Any:
    """Normalize a save value so only real differences compare unequal.

    The one difference that is never a loss is numeric spelling: the client
    reads several fields as LitJson doubles, so the server coerces whole
    numbers to floats when it serves them, and a level that leaves as `1` comes
    back as `1.0`. Comparing those as unequal would report every transfer as a
    failure.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _comparable(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [_comparable(item) for item in value]
    return value


def durable_state(document: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each account's progress, normalized and stripped of ephemeral fields."""
    accounts = document.get("accounts")
    if not isinstance(accounts, dict):
        return {}
    projection: dict[str, dict[str, Any]] = {}
    for account_id, account in accounts.items():
        userdata = account.get("userdata") if isinstance(account, dict) else None
        if not isinstance(userdata, dict):
            projection[account_id] = {}
            continue
        projection[account_id] = {
            field: _comparable(value)
            for field, value in userdata.items()
            if field not in EPHEMERAL_USERDATA_FIELDS
        }
    return projection


def as_this_build_reads_it(document: dict[str, Any]) -> dict[str, Any]:
    """The document a save becomes once this build has loaded it.

    A transfer is verified by comparing a save against itself on the other
    side, and the side that arrives has been through the server's load-time
    repairs. Those repairs are the point of having them -- one of them raises a
    Companion this project once minted at level 1 to the level it actually
    drops at -- so comparing an unrepaired save against a repaired one reports
    every one of them as lost progress.

    A tester met exactly that: `update` answered a successful update by
    printing their entire Companion box twice, saying the install "kept every
    account but not their progress", and telling them to restore the backup --
    which held the level 1 copy the update had just repaired. Reported on
    issue 84.

    So the baseline is migrated too, on a copy, and what remains after that is
    a real difference. `migrate_account` is the server's own list rather than a
    second one kept in step by hand.
    """
    migrated = copy.deepcopy(document)
    accounts = migrated.get("accounts")
    for account in (accounts.values() if isinstance(accounts, dict) else ()):
        if isinstance(account, dict) and isinstance(account.get("userdata"), dict):
            migrate_account(account)
    return migrated


#: How much of a differing value a message may carry. The box a save holds can
#: be hundreds of Companions long, and printing two of them cost one report
#: 85KB of console for a single changed level -- unreadable, and unactionable
#: for being unreadable. Short values still print whole, which is every scalar
#: a loss is normally spelled in.
VALUE_EXCERPT_CHARACTERS = 160


def _describe(value: Any) -> str:
    text = repr(value)
    if len(text) <= VALUE_EXCERPT_CHARACTERS:
        return text
    return f"{text[:VALUE_EXCERPT_CHARACTERS]}... ({len(text)} characters in all)"


def durable_state_differences(
    before: dict[str, Any], after: dict[str, Any],
) -> list[str]:
    """Name every way `after` fails to carry `before`'s progress.

    Checking that the account *identities* survived is not the same as checking
    that the saves did: a transfer that kept every account ID and zeroed the
    progress inside them passed that check and printed reassurance. This
    compares the progress itself and names the fields that moved, so the
    message a tester acts on is specific enough to act on.

    Pass the baseline through `as_this_build_reads_it` first wherever the two
    sides are separated by a load, or the server's own repairs answer as loss.
    """
    expected, actual = durable_state(before), durable_state(after)
    differences: list[str] = []
    for account_id in sorted(expected):
        if account_id not in actual:
            differences.append(f"account {account_id} is missing")
            continue
        was, now = expected[account_id], actual[account_id]
        for field in sorted(set(was) | set(now)):
            if field not in now:
                differences.append(f"account {account_id}: {field} is gone")
            elif field not in was:
                continue
            elif was[field] != now[field]:
                differences.append(
                    f"account {account_id}: {field} was {_describe(was[field])}, "
                    f"is now {_describe(now[field])}"
                )
    return differences


def _difference_key(difference: str) -> str:
    """The `account X: field` a difference is about, without its values."""
    for marker in (" was ", " is gone", " is missing"):
        head, found, _ = difference.partition(marker)
        if found:
            return head
    return difference


def transfer_differences(
    before: dict[str, Any], after: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """What a transfer lost, and what this build repaired on the way.

    The two sides of a transfer are separated by a load, and a load applies
    this build's own repairs -- so the arriving save is the departing one plus
    whatever `migrate_account` had to fix. Compared raw, every repair reads as
    lost progress; compared only against the migrated baseline, a field a
    migration *adds* reads as a field the device dropped. A difference has to
    survive both readings to be real, so only the fields that do are returned
    as losses, and the ones the migration alone accounts for are returned as
    repairs.
    """
    migrated = durable_state_differences(as_this_build_reads_it(before), after)
    raw = durable_state_differences(before, after)
    surviving = {_difference_key(difference) for difference in raw}
    lost = [
        difference for difference in migrated
        if _difference_key(difference) in surviving
    ]
    excused = {_difference_key(difference) for difference in lost}
    repaired = sorted({
        _difference_key(difference) for difference in raw
        if _difference_key(difference) not in excused
    })
    return lost, repaired


def _summarize_differences(differences: list[str], limit: int = 8) -> str:
    shown = differences[:limit]
    remainder = len(differences) - len(shown)
    text = "; ".join(shown)
    return f"{text}; and {remainder} more" if remainder else text


def default_backup_path(data_directory: Path, build_id: str) -> Path:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    return data_directory / BACKUP_DIRECTORY / f"{stamp}-{build_id[:12]}.json"


def write_backup(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf-8")


def export_state(adb: str, device: str, data_directory: Path, output: Path | None) -> Path:
    with tester_setup.adb_forward(adb, device, LOOPBACK_PORT) as port:
        build_id = wait_for_health(port)
        document = fetch_state(port)
    destination = output if output is not None else default_backup_path(data_directory, build_id)
    write_backup(destination, document)
    print(f"Exported the on-device save: {destination}")
    print(f"  build {build_id}")
    print(f"  {describe(document)}")
    findings = [finding for finding in validate_document(document) if finding.severity == "error"]
    if findings:
        # Worth saying, never worth refusing: this is the copy that exists, and
        # a flawed backup still beats no backup.
        print(f"  note: {len(findings)} validation error(s) in the exported save; `account_state validate` lists them")
    return destination


def import_state(
    adb: str, device: str, source: Path, confirmed: bool, force: bool,
) -> int:
    if not confirmed:
        raise OnDeviceStateError("import requires --yes")
    _, edited = read_document(source)
    errors = [finding.as_dict() for finding in validate_document(edited) if finding.severity == "error"]
    if errors and not force:
        raise OnDeviceStateError(
            f"{source} breaks {len(errors)} invariant(s) and was not imported; run "
            f"`python3 -m liminal_gate.account_state validate {source}` to see them, or pass --force"
        )
    with tester_setup.adb_forward(adb, device, LOOPBACK_PORT) as port:
        wait_for_health(port)
        current = fetch_state(port)
        # An import missing an account the device holds is far more likely to be
        # the wrong file than an intended deletion. Same reasoning, and the same
        # escape hatch, as `account_state apply`.
        lost = sorted(set(current.get("accounts", {})) - set(edited["accounts"]))
        if lost and not force:
            raise OnDeviceStateError(
                f"{source} is missing account(s) {', '.join(lost)} that the device holds; "
                f"pass --force if that is intended"
            )
        print(f"Replacing the on-device save ({describe(current)}) with {source} ({describe(edited)}).")
        active = push_state(port, edited)
        print(f"Imported. The device kept its previous save beside the new one as state.json.bak.1.")
        # The running client is mid-session against the save that just went
        # away, so the restart is part of the import rather than advice after it.
        tester_setup.force_stop(adb, device)
        launch_apk(adb, device)
        wait_for_health(port)
        verified = fetch_state(port)
    if verified.get("active_account_id") != active:
        raise OnDeviceStateError(
            f"the app restarted on account {verified.get('active_account_id')}, not the imported "
            f"{active}. The previous save is still on the device as state.json.bak.1."
        )
    # The device loaded the file that was pushed, so what it holds now is that
    # file as this build reads it. An older backup carrying anything a load
    # repairs is imported successfully and would otherwise be reported as
    # having arrived wrong.
    differences, _ = transfer_differences(edited, verified)
    if differences:
        raise OnDeviceStateError(
            f"the app restarted on the right account but not the imported progress: "
            f"{_summarize_differences(differences)}. The previous save is still on the device "
            f"as state.json.bak.1."
        )
    print(f"Verified after relaunch: {describe(verified)}")
    return 0


def _recovery_steps(backup: Path, device: str) -> str:
    return (
        f"\nThe installed app is signed with a different local key, so Android refused the update.\n"
        f"Your save is exported to {backup} and the install was left untouched.\n"
        f"\nTo continue, accepting that step 1 clears the app's data:\n"
        f"  1. python3 -m liminal_gate.on_device_setup --device {device} --replace-existing\n"
        f"  2. open the app, let it reach the title screen so it signs up, then close it\n"
        f"  3. python3 -m liminal_gate.on_device_state export --device {device} --output new-install.json\n"
        f"  4. read the new account id from new-install.json, then re-point your save at it:\n"
        f"     python3 -m liminal_gate.account_state adopt {backup} \\\n"
        f"       --from <your-account-id> --to <the-new-account-id> --yes\n"
        f"  5. python3 -m liminal_gate.on_device_state import --device {device} {backup} --yes\n"
        f"\nStep 4 matters: the client generates a new UUID when its data is cleared, and the\n"
        f"restored save has to name that UUID or the app opens as a new player.\n"
    )


def update(args: argparse.Namespace) -> int:
    adb = tester_setup.resolve_adb(args.adb)
    device = tester_setup.select_device(adb, args.device)
    validate_device(adb, device)
    backup: Path | None = None
    if tester_setup.package_installed(adb, device):
        launch_apk(adb, device)
        try:
            backup = export_state(adb, device, args.data_dir, None)
        except StateRouteUnavailable as error:
            # The first update onto a build that predates the route necessarily
            # lands here, and refusing outright would leave no way to ever
            # install a build that can be backed up. An in-place update over a
            # matching signature preserves app data on its own; the backup is
            # insurance against the paths that do not.
            if not args.allow_missing_backup:
                raise OnDeviceStateError(
                    f"{error} This update would proceed without a backup. An in-place update keeps "
                    f"the save on its own, and the build it installs can be exported afterwards, so "
                    f"rerun with --allow-missing-backup to accept that this one update is unprotected."
                ) from error
            print("Warning: the installed build cannot be exported, so this update has no backup.")
    else:
        print(f"{tester_setup.PACKAGE_NAME} is not installed on {device}; installing without a backup.")
    signed = prepare_on_device_apk(
        args.apk, args.resource_root, args.data_dir, args.host_source,
        args.build_tools, args.seed_state, args.dummy_dll_dir,
        args.disable_google_services,
    )
    print(f"Prepared private on-device APK: {signed}")
    if backup is not None:
        # The first export is minutes stale by now: preparing the APK hashes the
        # whole resource tree, and the old app is still running on the phone the
        # entire time. A tester kept playing through it, and the comparison below
        # then read their own new Companions, items and Energy as progress the
        # update had lost -- and offered a restore that would have thrown that
        # play away. So the baseline is taken again immediately before the
        # install, which leaves only seconds for the save to move. The earlier
        # export stays on disk, and is the one used if this one cannot be made.
        try:
            launch_apk(adb, device)
            backup = export_state(adb, device, args.data_dir, None)
        except OnDeviceStateError as error:
            print(f"Warning: could not refresh the backup just before installing ({error}); keeping {backup}.")
    try:
        tester_setup.install_apk(adb, device, signed, replace_existing=False, no_incremental=True)
    except tester_setup.TesterSetupError as error:
        if backup is None:
            raise
        print(_recovery_steps(backup, device))
        raise OnDeviceStateError(str(error)) from error
    launch_apk(adb, device)
    with tester_setup.adb_forward(adb, device, LOOPBACK_PORT) as port:
        wait_for_health(port)
        current = fetch_state(port)
    print(f"Installed and launched on {device}: {describe(current)}")
    if backup is not None:
        before, _ = read_document(backup)
        expected = json.loads(before)
        missing = sorted(set(expected.get("accounts", {})) - set(current.get("accounts", {})))
        if missing:
            raise OnDeviceStateError(
                f"the updated install is missing account(s) {', '.join(missing)} that {backup} holds. "
                f"Import that file to restore them: python3 -m liminal_gate.on_device_state import "
                f"--device {device} {backup} --yes"
            )
        # Every account still being present is not the same as every account
        # still holding its progress, and the reassurance below is only worth
        # printing once the progress itself has been compared -- against the
        # backup as *this* build reads it, because the new install has already
        # read it that way.
        differences, repaired = transfer_differences(expected, current)
        if differences:
            raise OnDeviceStateError(
                f"the updated install kept every account but not their progress: "
                f"{_summarize_differences(differences)}. Restore the backup: "
                f"python3 -m liminal_gate.on_device_state import --device {device} {backup} --yes"
            )
        print(f"  the save survived the update; backup retained: {backup}")
        # Named rather than passed over in silence: a repair changes what the
        # player sees -- the one that prompted this raised a Companion from
        # level 1 to the level it drops at -- and a tester who notices deserves
        # to have been told which fields moved and that nothing was lost.
        if repaired:
            print(
                f"  this build repaired {_summarize_differences(repaired)} on load; "
                f"that is a fix being applied, not progress lost"
            )
    else:
        print("  no backup existed, so nothing could be compared against.")
    return 0


def _add_connection_options(parser: argparse.ArgumentParser, *, defaults: bool) -> None:
    """Declare the options that name the device, on the parser and each command.

    They are accepted on both sides of the subcommand because every documented
    invocation writes them after it -- `export --device SERIAL` -- and argparse
    otherwise refuses that form with `unrecognized arguments`, which reads as a
    broken checkout rather than as a word order.  The per-command copies
    suppress their defaults so that omitting one there leaves whatever the
    parser before the subcommand parsed, instead of overwriting it with None.
    """
    def default(value: object) -> object:
        return value if defaults else argparse.SUPPRESS

    parser.add_argument("--adb", default=default("adb"))
    parser.add_argument(
        "--device", default=default(None),
        help="adb serial; required only when multiple devices are ready",
    )
    parser.add_argument("--data-dir", type=Path, default=default(DEFAULT_DATA))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="liminal_gate.on_device_state", description=__doc__)
    _add_connection_options(parser, defaults=True)
    subparsers = parser.add_subparsers(dest="command", required=True)
    export_parser = subparsers.add_parser("export", help="copy the on-device save to this computer")
    export_parser.add_argument("--output", type=Path, help="where to write it; defaults under the data directory")
    import_parser = subparsers.add_parser("import", help="replace the on-device save with a local file")
    import_parser.add_argument("source", type=Path)
    import_parser.add_argument("--yes", action="store_true")
    import_parser.add_argument("--force", action="store_true", help="import despite validation errors or a missing account")
    update_parser = subparsers.add_parser("update", help="back the save up, then rebuild and reinstall over it")
    update_parser.add_argument("--apk", type=Path, default=DEFAULT_APK)
    update_parser.add_argument("--resource-root", type=Path, default=DEFAULT_RESOURCES)
    update_parser.add_argument("--host-source", type=Path, default=DEFAULT_HOST_SOURCE)
    update_parser.add_argument("--build-tools", type=Path)
    update_parser.add_argument("--dummy-dll-dir", type=Path, default=tester_setup.DEFAULT_DUMMY_DLL)
    update_parser.add_argument("--seed-state", action="store_true", help="include the optional first-install-only seed state")
    update_parser.add_argument(
        "--allow-missing-backup", action="store_true",
        help="update even though the installed build predates the save-transfer route and cannot be exported",
    )
    update_parser.add_argument(
        "--disable-google-services", action="store_true",
        help="rebuild with the client's Google Play Services bind actions made unresolvable",
    )
    for command in (export_parser, import_parser, update_parser):
        _add_connection_options(command, defaults=False)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    # Ahead of every resolver, exactly as `tester_setup` and `on_device_setup`
    # do it. `update` rebuilds the APK through the same code path they use, so
    # it needs the same SDK, JDK, dumper, and disassembler locations; `export`
    # and `import` need at least the recorded `adb`. Without this the doctor
    # could install a tool, `on_device_setup` could use it, and the command
    # here would still report it missing -- with no flag able to name it.
    toolchain.load_and_apply(args.data_dir)
    try:
        if args.command == "update":
            return update(args)
        adb = tester_setup.resolve_adb(args.adb)
        device = tester_setup.select_device(adb, args.device)
        if args.command == "export":
            export_state(adb, device, args.data_dir, args.output)
            return 0
        return import_state(adb, device, args.source, args.yes, args.force)
    except (OnDeviceStateError, OnDeviceSetupError, AccountStateError, tester_setup.TesterSetupError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"on-device state: {error}") from error


if __name__ == "__main__":
    raise SystemExit(main())
