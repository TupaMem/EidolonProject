# Updates on the running phone

`packages/eidolon-update` finds and installs what can be renewed without the PC.
hyprphone's Settings > About > Update shows it next to the shell's own version. Not run
on a phone yet: tests with a stand-in for pacman and GitHub (`tests/test_update.py`).

| What | Where from | How it gets newer |
| --- | --- | --- |
| Arch's packages | its mirrors | `eidolon-update install` |
| our packages (`eidolon-*`) | the release `eidolon-packages`, made by CI on `main`, checked against its `SHA256SUMS` | the same, in the same `pacman -Syu` |
| the small Android's binaries | the release named in `android-tools.lock` | the same, after a new `eidolon-android` (`eidolon-android-fetch`) |
| the shell | git | its own `update.sh`, after the system: its Hyprland plugin is built for the installed Hyprland |
| kernel and modules, start-up (`ci/live`, `ci/boot`), system scripts (`scripts/arch`), profiles, Android's images with [Google's services](ANDROID_APPS.md#googles-services) | this repository and, for those, MindTheGapps | a new image from the PC: `scripts/live/eidolon-live-arch.sh` |

Arch and our packages go in one transaction on purpose. Ours are built against the Arch
of that day, and an update of only one side is a partial upgrade, which Arch does not
support.

Nothing here writes to the phone's partitions. While the root is in RAM
(`/etc/eidolon-live`) an update lasts until the next start, which brings back what the
image and the installer put there; the page says so.

Whether the image is old is asked from GitHub: the commit in `/etc/eidolon-release`
against `main`, and only files that need an image count. An image made from work that was
never pushed cannot be compared.

| Command | Does |
| --- | --- |
| `eidolon-update status` | JSON, without root or network |
| `eidolon-update check` | looks at the three sources; pacman's own lists stay as they are |
| `eidolon-update install` | updates; log in `/run/eidolon-update/log` |
| `eidolon-update tools` | installs the compilers for a build of the shell's own programs; answers when done |
| `eidolon-update tools-off` | removes them again, unless they were the owner's |

The desktop user has no login session for polkit to ask, so, as with the small Android, a
socket stands between (`/run/eidolon-update.sock`, group `video`; the command uses it by
itself when it is not root). It takes the words
`check`, `install`, `tools` and `tools-off` and nothing else: what is installed is not the asker's to choose.
What has to start again afterwards (`last.restart`: `android`, `session`) is told, not done.
