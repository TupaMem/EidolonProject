"""Google's services in the Android images: on unless refused, old images made anew, and never
at the price of having no Android at all (scripts/lib/android-images.sh)."""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_lineage import lineage_zip, make_payload  # noqa: E402

TOOLS = ("fakeroot", "mkfs.erofs", "fsck.erofs", "debugfs", "mke2fs", "unzip")
STUB = '''#!/bin/sh
# In place of eidolon-android-images.sh: says what it was asked for.
echo "build gapps=${EIDOLON_GAPPS##*/}"
[ -z "${FAIL:-}" ] || exit 1
. "$(dirname "$0")/../lib/android-images.sh"
mkdir -p "$2"; echo new > "$2/SHA256SUMS"; gapps_mark > "$2/GAPPS"
'''


class Tree:
    """A copy of the scripts with a release of its own, from a file:// address."""

    def __init__(self, d: Path, stub: bool) -> None:
        self.d, self.repo, self.out = d, d / "repo", d / "images"
        for f in ("scripts/lib/android-images.sh", "scripts/host/eidolon-android-images.sh",
                  "scripts/host/gapps.list", "packages/eidolon-android/trim.list",
                  "scripts/lineage/lineage_extract.py", "scripts/live/eidolon_live_patch.py"):
            (self.repo / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / f, self.repo / f)
        self.list = self.repo / "scripts/host/gapps.list"
        if stub:
            (self.repo / "scripts/host/eidolon-android-images.sh").write_text(STUB.replace("#!/bin/sh", "#!/bin/bash"))
        self.release = d / "server/MindTheGapps-test.zip"
        self.release.parent.mkdir()
        with zipfile.ZipFile(self.release, "w") as z:
            for name in ("product/apex/com.google.android.gmssystem.prodvic.apex", "product/priv-app/Phonesky/Phonesky.apk",
                         "product/priv-app/Velvet/Velvet.apk", "product/etc/sysconfig/google.xml",
                         "product/overlay/GmsOverlay.apk", "product/overlay/GmsSettingsOverlay.apk",
                         "product/overlay/GmsSettingsProviderOverlay.apk",
                         "system_ext/priv-app/GoogleServicesFramework/GoogleServicesFramework.apk",
                         "system_ext/etc/permissions/p.xml"):
                z.writestr(f"system/{name}", name)
        text = []
        for line in self.list.read_text().splitlines():
            if line.startswith("url "):
                line = f"url file://{self.release}"
            elif line.startswith("sha256 "):
                line = f"sha256 {hashlib.sha256(self.release.read_bytes()).hexdigest()}"
            text.append(line)
        self.list.write_text("\n".join(text) + "\n")
        self.zip = d / "lineage-test-dodge-signed.zip"
        self.zip.write_bytes(b"x")

    def make(self, **env: str) -> subprocess.CompletedProcess:
        e = {k: v for k, v in os.environ.items() if not k.startswith("EIDOLON_")}
        e.update(XDG_CACHE_HOME=str(self.d / "cache"), **env)
        return subprocess.run(["bash", "-c", 'set -Eeuo pipefail; source "$1"; make_android_images "$2" "$3" || exit 1', "-",
                               str(self.repo / "scripts/lib/android-images.sh"), str(self.out), str(self.zip)],
                              env=e, capture_output=True, text=True, timeout=120)

    def old(self, mark: str | None) -> None:
        self.out.mkdir(exist_ok=True)
        (self.out / "SHA256SUMS").write_text("old\n")
        (self.out / "GAPPS").unlink(missing_ok=True)
        if mark is not None:
            (self.out / "GAPPS").write_text(mark + "\n")

    def sums(self) -> str:
        return (self.out / "SHA256SUMS").read_text().strip()

    def mark(self) -> str:
        return (self.out / "GAPPS").read_text().strip()


@unittest.skipUnless(shutil.which("unzip") and shutil.which("curl"), "needs unzip and curl")
class ChoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Tree(Path(tmp.name), stub=True)

    def made(self, r: subprocess.CompletedProcess, out: str) -> None:
        self.assertEqual((r.returncode, r.stdout.strip()), (0, out), r.stderr)

    def test_google_comes_unless_refused_and_fitting_images_stay(self) -> None:
        t = self.t
        self.made(t.make(), f"build gapps={t.release.name}")
        self.made(t.make(), "")
        self.made(t.make(EIDOLON_GAPPS="0"), "build gapps=0")
        self.assertEqual(t.mark(), "none")
        self.made(t.make(EIDOLON_GAPPS="0"), "")
        self.made(t.make(), f"build gapps={t.release.name}")

    def test_images_from_before_and_of_another_choice_are_made_anew(self) -> None:
        for mark in (None, "none", "0123456789abcdef"):
            self.t.old(mark)
            self.made(self.t.make(), f"build gapps={self.t.release.name}")
        self.t.list.write_text(self.t.list.read_text() + "product/priv-app/Velvet/*\n")
        self.made(self.t.make(), f"build gapps={self.t.release.name}")
        # A word more in a comment is no other choice.
        self.t.list.write_text("# new\n" + self.t.list.read_text())
        self.made(self.t.make(), "")

    def test_no_release_costs_no_android(self) -> None:
        t = self.t
        t.release.rename(t.d / "gone")
        r = t.make()
        self.made(r, "build gapps=0")
        self.assertIn("no Google services this time", r.stderr)
        self.assertEqual(t.mark(), "none")
        r = t.make()   # said every time, and not built every time
        self.made(r, "")
        self.assertIn("no Google services this time", r.stderr)
        (t.d / "gone").rename(t.release)
        self.made(t.make(), f"build gapps={t.release.name}")

    def test_a_wrong_or_broken_release_is_not_used(self) -> None:
        t = self.t
        good = t.release.read_bytes()
        cached = t.d / "cache/eidolon/gapps" / t.release.name
        cached.parent.mkdir(parents=True)
        cached.write_bytes(b"broken")
        self.made(t.make(), f"build gapps={t.release.name}")
        self.assertEqual(cached.read_bytes(), good)
        cached.unlink()
        Path(f"{cached}.part").write_bytes(good[:100])   # a download cut off goes on
        t.old(None)
        self.made(t.make(), f"build gapps={t.release.name}")
        cached.unlink()
        t.release.write_bytes(b"something else")
        t.old("0123456789abcdef")
        self.made(t.make(), "")
        self.assertEqual(t.sums(), "old")
        self.assertEqual(list(cached.parent.iterdir()), [])
        self.made(t.make(EIDOLON_GAPPS=str(t.zip)), "")

    def test_what_is_there_stays_when_nothing_can_be_made(self) -> None:
        t = self.t
        t.old(None)
        r = t.make(FAIL="1")
        self.assertEqual((r.returncode, t.sums()), (0, "old"), r.stderr)
        self.assertIn("those of before", r.stderr)
        t.zip.unlink()
        r = t.make()
        self.assertEqual((r.returncode, r.stdout, t.sums()), (0, "", "old"), r.stderr)
        self.assertIn("no LineageOS zip", r.stderr)
        shutil.rmtree(t.out)
        self.assertEqual(t.make().returncode, 1)

    def test_a_folder_named_by_hand_is_not_replaced(self) -> None:
        self.t.old(None)
        r = self.t.make(EIDOLON_ANDROID_IMAGES_DIR=str(self.t.out))
        self.made(r, "")
        self.assertEqual(self.t.sums(), "old")
        self.assertIn("taken as it is", r.stderr)


@unittest.skipUnless(all(shutil.which(t) for t in TOOLS), "needs " + ", ".join(TOOLS))
class ImageTests(unittest.TestCase):
    """The real script on a small LineageOS zip."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Tree(Path(tmp.name), stub=False)

    def lineage(self, sdk: str = "37", abi: str = "arm64-v8a") -> None:
        parts = {"vendor": b"\0" * 4096}
        for p, files in {"system": {"system/build.prop": f"ro.build.version.sdk={sdk}\nro.system.product.cpu.abilist={abi}\n"},
                         "system_ext": {"priv-app/SystemUI/SystemUI.apk": "x", "etc/a": "a"},
                         "product": {"etc/b": "b"}, "odm": {"etc/c": "c"}}.items():
            src = self.t.d / "src" / p
            shutil.rmtree(src, ignore_errors=True)
            for name, text in files.items():
                (src / name).parent.mkdir(parents=True, exist_ok=True)
                (src / name).write_text(text)
            img = self.t.d / f"{p}.raw"
            img.unlink(missing_ok=True)
            subprocess.run(["mkfs.erofs", "--quiet", str(img), str(src)] if p == "odm" else
                           ["mke2fs", "-q", "-t", "ext4", "-d", str(src), str(img), "2M"], check=True, capture_output=True)
            parts[p] = img.read_bytes()
        lineage_zip(self.t.zip, make_payload(parts))

    def files(self, image: str) -> set[str]:
        x = self.t.d / "x"
        shutil.rmtree(x, ignore_errors=True)
        subprocess.run(["fsck.erofs", f"--extract={x}", str(self.t.out / f"{image}.img")], check=True, capture_output=True)
        return {str(f.relative_to(x)) for f in x.rglob("*") if f.is_file()}

    def test_the_listed_files_and_no_others_are_added(self) -> None:
        self.lineage()
        r = self.t.make()
        self.assertEqual(r.returncode, 0, r.stderr)
        product = self.files("product")
        self.assertLessEqual({"etc/b", "etc/sysconfig/google.xml", "priv-app/Phonesky/Phonesky.apk",
                              "apex/com.google.android.gmssystem.prodvic.apex"}, product)
        self.assertNotIn("priv-app/Velvet/Velvet.apk", product)
        self.assertEqual(self.files("system_ext"), {"etc/a", "etc/permissions/p.xml",
                         "priv-app/GoogleServicesFramework/GoogleServicesFramework.apk"})
        self.assertNotIn("none", self.t.mark())
        self.assertNotIn("GAPPS", self.t.sums())
        r = self.t.make(EIDOLON_GAPPS="0")
        self.assertEqual((r.returncode, self.files("product")), (0, {"etc/b"}), r.stderr)

    def test_another_android_is_built_without_and_says_so_every_time(self) -> None:
        for sdk, abi in (("36", "arm64-v8a"), ("37", "x86_64")):
            self.lineage(sdk, abi)
            shutil.rmtree(self.t.out, ignore_errors=True)
            r = self.t.make()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"this Android is SDK {sdk} on {abi}", r.stderr)
            self.assertEqual(self.files("product"), {"etc/b"})
            self.assertRegex(self.t.mark(), r"^none [0-9a-f]{16}$")
            sums = self.t.sums()
            r = self.t.make()
            self.assertIn("comes without Google's services", r.stderr)
            self.assertEqual((r.returncode, self.t.sums()), (0, sums))


class NotOursTests(unittest.TestCase):
    def test_google_s_apps_are_made_on_the_pc_only(self) -> None:
        for f in [*ROOT.glob(".github/workflows/*.yml"), *ROOT.glob("ci/**/*.sh"), *ROOT.glob("scripts/ci/*.*")]:
            text = f.read_text(errors="replace")
            self.assertNotIn("eidolon-android-images.sh", text, f)
            self.assertNotIn("MindTheGapps", text, f)
        ignored = (ROOT / ".gitignore").read_text()
        self.assertIn("/eidolon-live-work/", ignored)

    def test_the_list_names_one_checked_release_and_what_it_is_for(self) -> None:
        text = (ROOT / "scripts/host/gapps.list").read_text()
        self.assertRegex(text, r"(?m)^url https://github\.com/MindTheGapps/\S+\.zip$")
        self.assertRegex(text, r"(?m)^sha256 [0-9a-f]{64}$")
        self.assertRegex(text, r"(?m)^sdk \d+$")
        self.assertRegex(text, r"(?m)^abi \S+$")


if __name__ == "__main__":
    unittest.main()
