# Run the server inside the Android APK

This is the self-hosted setup: one private APK contains the reviewed Terra
Battle client, the compatibility server, and your matching resource tree. When
you open the app, it starts the server on Android loopback and waits for a
matching health response before starting Unity. You do not keep a Python server
running on another computer, choose a port, or configure Wi-Fi routing.

Status: the build, package, loopback service, one exact resource response, and
force-stop/relaunch path have passed on an API 34 ARM64 emulator, and an
operator has since reached real gameplay progress on physical ARM64 hardware.
Three things are still pending: matching an installed artifact against the
final source-exact build hash, an ARMv7 runtime, and a Chapter 2-1 clear backed
by preserved request traces. Treat this as a private testing path, not a
completed physical-device certification.

## Known-good setups

Configurations an operator has actually run, and what each one establishes.
Nothing outside this table is claimed; an entry is the report, not a
certification.

| Build host | Device | Android | Established |
| --- | --- | --- | --- |
| Windows | Pixel 7 Pro (`arm64-v8a`) | 15 | Install, launch, and real gameplay progress with the combined APK. `on_device_state export` read the running embedded server over USB, and `update` rebuilt and installed in place with the accounts intact. `import` was not exercised, and the installed artifact was not matched against the final source-exact hash. |
| Windows | Galaxy A25 5G (SM-A253Z) | 17 | Install, launch, and gameplay with the combined APK and no computer running. The same device also completed the separate-server verification flow, including the relaunch, with `--disable-google-services`. |
| — | API 34 ARM64 emulator, Google Play image with Translated ABI | 14 | Build, package, loopback health gate, one manifest-selected resource served with exact size and SHA-256, and recovery after force-stop/relaunch in a new process. |

The Pixel 7 Pro entry is `arm64-v8a` only — that device accepts 64-bit apps
alone, so it cannot stand in for the pending ARMv7 runtime check. For the
client's own Android boundary, including the Android 16 launch crash and the
API 29 install refusal, see
[Android host compatibility](../COMPATIBILITY_SCOPE.md#android-host-compatibility).

## Before you start

You need:

- a physical Android device or emulator running API 24 or newer;
- an `arm64-v8a` or `armeabi-v7a` runtime;
- USB debugging and enough USB access for `adb devices -l` to show `device`
  (see [Prepare the phone](#prepare-the-phone) below, which is where most first
  setups stall);
- at least 4 GiB free in the device's `/data` partition;
- several GiB of temporary space on the build computer;
- your own Terra Battle Android 5.5.7-170 APK and matching Android resources;
- this complete source checkout, including `android-host/`.

The reviewed source APK must have SHA-256
`f2c0ffa188255f4694f0f60e898a58b372c2cc3fff7dd312a01d593189bd7a15`.
Setup refuses a different APK instead of guessing that its binary layout is
compatible. Do not commit, upload, or redistribute the generated APK, resource
tree, signing key, or save.

Run every command below from the project folder containing `README.md`,
`liminal_gate/`, and `android-host/`.

The examples use a Unix shell and `python3`. In PowerShell, use `py -3`, replace
a trailing `\` with a backtick, use `New-Item -ItemType Directory -Force` for
`mkdir -p`, and use `Copy-Item` for `cp`.

One exception, and it is the one that misleads: after step 2 activates the
virtual environment, use plain `python` rather than `py -3`. Naming a version
makes the launcher skip the active environment, so `py -3` from a `(.venv)`
prompt runs the system Python instead.

## Prepare the phone

Four separate settings, and every one of them has stopped a setup that was
otherwise correct. Do all four before running anything.

1. **Developer options.** Settings → About phone → tap **Build number** seven
   times.
2. **USB debugging**, inside Developer options. Some phones — Samsung notably —
   switch this back off by themselves after a period of inactivity. If a command
   that worked earlier now reports no device, check this switch first; nothing
   about your setup has changed.
3. **USB mode: File Transfer.** Plugging the cable in is not enough. Pull down
   the notification that says *Charging this device via USB* and change it to
   **File Transfer / Android Auto** (wording varies). In Charging mode `adb`
   sees nothing at all, which reads exactly like a broken cable — though a
   charge-only cable does the same thing, so try another cable if the mode is
   already right.
4. **Install via USB.** On Samsung and Xiaomi this is a *separate* Developer
   options switch from USB debugging ("Install via USB", or "USB debugging
   (Security settings)"). Without it the build finishes and the install is
   refused at the last step.

Then plug the phone in and check that the computer sees it:

```sh
adb devices -l
```

You want a line ending in `device`. `unauthorized` means the phone is waiting for
you to answer its **Allow USB debugging** prompt — unlock the screen and tap
Allow, ticking *Always allow from this computer*. An empty list means item 3 or
the cable.

**You do not need the serial number.** With one device connected, every command
below finds it by itself; `--device` exists only for when `adb devices` lists
more than one. If you do pass it, use the serial from the first column of
`adb devices -l` — the number in Settings is not always the same string.

## 1. Put your private inputs in place

The default paths are:

```text
local-input/
  terra-battle-5.5.7-170.apk
  resources/
    data_u2017/
      android/
        BG/
        Scenario/
        ...other resource categories...
user-data/
android-host/
```

Create the private directories if needed:

```sh
mkdir -p local-input/resources/data_u2017/android user-data
```

The resource root is the final `android/` directory whose immediate children
include categories such as `BG`, `Scenario`, and `Pieces`. If your inputs live
elsewhere, keep them there and pass `--apk` and `--resource-root` to both the
check and the real command.

## 2. Install and check the build tools

Using a virtual environment avoids system-Python package restrictions:

```sh
python3 -m venv .venv
source .venv/bin/activate
```

In PowerShell, that is two commands as well. Run the first, wait for it to
finish, then run the second:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

The prompt shows `(.venv)` once the environment is active. Keep that window
open: the remaining commands need it.

**From here on, `py -3` is the wrong command.** `py -3 -m venv` above was
correct — there was no environment yet — but once `(.venv)` is showing, spelling
out a version makes the launcher skip the environment and run the system Python.
Anything installed that way lands where `.venv` cannot see it, and the checks
below then report it missing. Use plain `python -m`, or
`.\.venv\Scripts\python.exe -m`.

**If activation is refused** with `running scripts is disabled on this system`,
you do not have to change any policy. Activation is a convenience; naming the
environment's own interpreter does the same thing, because setup installs
packages with the interpreter running it rather than whatever `pip` is on
`PATH`. Use this in place of every `python3` below and skip activation
entirely:

```powershell
.\.venv\Scripts\python.exe -m liminal_gate.doctor --install-missing
```

If you would rather activate, relax the policy for the current window only —
no administrator, nothing persisted:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
```

`-Scope CurrentUser RemoteSigned` makes it persistent for your account. Should
either be ignored, a policy set by your organization outranks it;
`Get-ExecutionPolicy -List` names the scope that is winning, and that one needs
an administrator. Reach for `Unrestricted` last: it is broader than this needs.

Let the project inspect the toolchain and install what it safely can:

```sh
python3 -m liminal_gate.doctor --install-missing
```

Vendor tools and their recorded locations stay under ignored `user-data/`;
required Python packages install into the active virtual environment. The
doctor asks before accepting Android SDK licences. If no installed tool can
read AArch64, it adds Google's pinned side-by-side NDK and records that
package's `llvm-objdump`; it does not install Android Studio. Keep this
environment active for the remaining commands. See
[Installing the tools](install-tools.md) for manual and platform-specific
alternatives.

Now run the non-mutating check, with the device you intend to use connected:

```sh
python3 -m liminal_gate.on_device_setup --check
```

Fix every `FAIL` before continuing — the real command needs the same things and
will stop at the same place. A missing Gradle cache is only a warning: the real
command downloads the pinned, checksum-verified Gradle 8.11.1 distribution into
`user-data/work/`.

Add `--device YOUR_ADB_SERIAL` only if `adb devices -l` lists more than one
target. When using non-default inputs, repeat them exactly:

```sh
python3 -m liminal_gate.on_device_setup --check \
  --apk /path/to/terra-battle-5.5.7-170.apk \
  --resource-root /path/to/data_u2017/android
```

## 3. Build, install, and launch

With the default file layout, and the phone connected:

```sh
python3 -m liminal_gate.on_device_setup
```

This one command:

1. validates the immutable source APK and resources;
2. derives all catalogs required by the supported local game;
3. patches API and resource traffic to fixed `127.0.0.1:8002`;
4. builds the dual-ABI embedded Python host;
5. packages the complete resource tree without a second extracted device copy;
6. signs `user-data/on-device-liminal-gate.apk` with the checkout's local key;
7. installs it with ADB incremental installation disabled; and
8. launches the exact replacement activity.

The first build is substantial: the validated retained tree produced a roughly
1.0-GiB APK. Leave the device connected and do not interrupt the command while
it is signing or installing. The command succeeds only after printing both:

```text
Prepared private on-device APK: user-data/on-device-liminal-gate.apk
Installed and launched on YOUR_ADB_SERIAL. The embedded server binds only to 127.0.0.1:8002.
```

The game starts on the phone by itself when this finishes, which is the clearest
sign that everything worked. Watch the screen during the install: it may ask you
to allow an install over USB.

To build without changing a device, use:

```sh
python3 -m liminal_gate.on_device_setup --prepare-only
```

If this phone already has the separate-server test client installed, clear that
client's data before the first launch of the combined APK. Both builds use the
same package name and, from the same checkout, the same signing key, so Android
installs the combined APK as an update and keeps the old client's data. The
client then logs straight in with the account it made on your computer's server,
which the fresh embedded server has never seen. The result is a Network Error
right after launch. Clear it with:

```sh
adb -s YOUR_ADB_SERIAL shell pm clear com.mistwalkercorp.guardians
```

Then start from New Game. Do this only for a *first* combined install over a
separate-server client: once the combined APK has its own progress, clearing
its data deletes that save (see [Protect the on-device save](#protect-the-on-device-save)).
To carry the workstation progress across instead, use `--seed-state`, described
in the same section.

## 4. Verify startup and play

The app briefly shows **Starting local service…**. Unity appears only after the
embedded server answers `/healthz` with the build ID compiled into that same
package. Once the game appears, the setup process on the computer may exit; no
separate server terminal or LAN address is needed.

Complete the normal client flow:

1. Title screen → New Game → tutorial summons and party steps.
2. Complete Borderlands 1-1 through 1-5.
3. On World Map, select `Ch 2: To the Capital` and complete section 1.
4. Confirm section 2 is marked **New** and World Map shows **210 Coins**.
5. Force-stop the app, reopen it from the launcher, and confirm the same
   progress and Coin display return.

That last restart is important: reopening the app starts a new embedded service
with the existing app-private state. A successful build or health screen alone
does not prove gameplay or persistence.

## Look up where a drop comes from

The package carries a generated reference to what each stage can yield, at the
rates the recovered tables state. Open it in the phone's own browser:

```
http://127.0.0.1:8002/local/compendium
```

Type `http://`. The server has no certificate, so a browser that upgrades the
address to `https://` reports *"This site can't provide a secure connection"* —
which says nothing about the route, and is the one wrong turn worth naming here.

This works with no cable and no computer because the server *is* this phone: it
listens on loopback, and the browser beside it is a loopback client. That also
means nothing else on your network can reach this copy — a consequence of the
binding rather than a rule about the page. (A [dedicated
server](dedicated-server.md) serves the same route to the devices it serves the
game to.)

A JSON `no_local_drop_compendium` reply means the build predates the page.
Rebuild the APK to get it.

## Protect the on-device save

The combined APK keeps its server state and replay records in the app's private
files directory. Copy that state to this computer before you rely on it:

```sh
python3 -m liminal_gate.on_device_state export
```

The app must be open and past the loading screen; the export reads the running
server over USB and changes nothing on the device. See
[The on-device save](saves.md#the-on-device-save) for `import` and `update`.

Updating an install with another build from the same checkout normally uses the
same local signing key and preserves app data. Do **not** uninstall the app,
clear its storage in Android settings, or use `--replace-existing` after you
have progress you care about. Those paths destroy the on-device save, and
restoring an export onto a cleared install additionally requires re-pointing it
at the client's newly generated UUID. Preserve the checkout's local signing key
too: losing it does not erase the installed save immediately, but it prevents a
future build from updating that install in place.

An export is also the answer to a save the app will not load. The state
document has no schema version and no migration step, so a future revision that
changes its shape can leave a perfectly intact save unreadable — and the
retained `.bak.N` copies beside it are inside app-private storage, where the
recovery advice the server prints cannot be carried out. An export taken while
the old build still ran is the copy that survives that.

Advanced users can seed a *new* install from an existing workstation-hosted
server state before the app has created any state of its own. Stop the
separate server first, then:

```sh
cp user-data/bootstrap-state.json user-data/seed-state.json
python3 -m liminal_gate.on_device_setup --seed-state
```

`--seed-state` reads exactly `<data-dir>/seed-state.json`, embeds that private
file in the generated APK, and copies it only when `state.json` does not already
exist on the device. It never overwrites an existing on-device save. This seeds
the server document; it does not change the Android client's device UUID or
guarantee that an account created on another device becomes active. Test a
migration on a disposable install before relying on it. A seeded APK contains
the save, so protect it as carefully as the save itself and never share or
commit it.

## Rebuild or update

Update the source, then rerun the same command with the same `--data-dir`. The
local signing key under `user-data/` lets Android update the package in place,
and the existing on-device save remains in app data.

> **Whatever you do, keep the folder you already have.** Your signing key, your
> derived catalogs, and your tuning are all inside it, under `user-data/`, and
> none of them comes from the download. Lose the key and Android will refuse to
> update the installed app ever again — the only way back is an uninstall, which
> takes the save with it.

With a clone, that is `git pull`. If you downloaded a zip instead, extract the
new one **over** the existing folder and let it overwrite — do not delete the
old folder first, and do not extract to a fresh location and copy the APK across.
The zip contains no `user-data/` and no `local-input/`, so overwriting leaves
both untouched.

Then, from that same folder, activate the environment you already made and rerun
the one command. There is no need to recreate the virtual environment:

```sh
source .venv/bin/activate
python3 -m liminal_gate.on_device_setup
```

```powershell
.\.venv\Scripts\Activate.ps1
python -m liminal_gate.on_device_setup
```

Recreating `.venv` does no harm, but it re-downloads everything. If activation is
refused on Windows, skip it and use `.\.venv\Scripts\python.exe -m ...` as in
step 2. Note that a changelog entry saying "server restart" still means a rebuilt
APK here: on this route the server is inside the app, so the command above is how
every fix reaches the phone.

If Android reports a signature mismatch, stop before using
`--replace-existing`. That flag uninstalls the current app and clears its private
state. It is appropriate only for a disposable install or a device with no save
you need. See [On-device APK troubleshooting](troubleshooting.md#on-device-apk).

## What stays private

The build computer retains the signing key, derived catalogs, Gradle cache,
staging files, and `user-data/on-device-liminal-gate.apk`. Android retains the
installed package and app-private state. [What setup generates](generated-files.md)
explains which workstation files are reproducible and which must be preserved.

For implementation and validation evidence rather than operator steps, see
[Private on-device compatibility server](on-device-server-idea.md).
