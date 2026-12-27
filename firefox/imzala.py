#!/usr/bin/env python3
"""Firefox eklentisini Mozilla'ya imzalatır ve firefox/updates.json dosyasını günceller.

  python3 firefox/imzala.py                 paketi hazırlar, denetler, imzalatır
  python3 firefox/imzala.py --imzali X.xpi  elle imzalatılmış dosyayı kullanır
  python3 firefox/imzala.py --denetle       yalnız Mozilla denetçisini çalıştırır
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from mcdm import VERSION, browser  # noqa: E402

WEB_EXT = "web-ext@10.10.0"
FFMPEG_URL = "https://unpkg.com/@ffmpeg/core@0.12.10/dist/umd"
KEY_FILE = Path.home() / "KEYS" / "mozilla-addons.env"
KEY_NAMES = ("WEB_EXT_API_KEY", "WEB_EXT_API_SECRET")
UPDATES = ROOT / "firefox" / "updates.json"
OUTPUT = ROOT / "dist" / browser.FIREFOX_XPI_NAME


def read_keys(path=KEY_FILE):
    if not path.is_file():
        raise SystemExit(f"Anahtar dosyası yok: {path}")
    if path.stat().st_mode & 0o077:
        raise SystemExit(f"Anahtar dosyasını başkaları okuyabiliyor. Önce: chmod 600 {path}")
    keys = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() in KEY_NAMES:
            keys[name.strip()] = value.strip().strip("\"'")
    missing = [name for name in KEY_NAMES if not keys.get(name)]
    if missing:
        raise SystemExit(f"{path} içinde eksik: {', '.join(missing)}")
    return keys


def check_signed(xpi, version=VERSION):
    with zipfile.ZipFile(xpi) as z:
        names = set(z.namelist())
        manifest = json.loads(z.read("manifest.json"))
    if "META-INF/mozilla.rsa" not in names:
        raise SystemExit("Dosyada Mozilla imzası yok.")
    gecko = manifest.get("browser_specific_settings", {}).get("gecko", {})
    if gecko.get("id") != browser.FIREFOX_GECKO_ID:
        raise SystemExit(f"Eklenti kimliği farklı: {gecko.get('id')}")
    if manifest.get("version") != version:
        raise SystemExit(f"Eklenti sürümü {manifest.get('version')}, uygulama {version}.")
    if gecko.get("update_url") != browser.FIREFOX_UPDATE_URL:
        raise SystemExit("Eklentide update_url yok ya da farklı; otomatik güncellenemez.")


def update_manifest(xpi, version=VERSION):
    digest = hashlib.sha256(Path(xpi).read_bytes()).hexdigest()
    return {"addons": {browser.FIREFOX_GECKO_ID: {"updates": [{
        "version": version,
        "update_link": f"{browser.FIREFOX_RELEASES}/download/v{version}/{browser.FIREFOX_XPI_NAME}",
        "update_hash": f"sha256:{digest}",
        "applications": {"gecko": {"strict_min_version": browser.FIREFOX_MIN_VERSION}},
    }]}}}


def source_archive(extension, tmp, version=VERSION):
    folder = Path(tmp) / "kaynak"
    shutil.copytree(extension, folder / "extension")
    vendor = "".join(f"- vendor/{name}  SHA-256 {hashlib.sha256((extension / 'vendor' / name).read_bytes()).hexdigest()}\n"
                     f"  {FFMPEG_URL}/{name}\n" for name in ("ffmpeg-core.js", "ffmpeg-core.wasm"))
    (folder / "README-REVIEWERS.md").write_text(
        f"# Linux Download Manager {version} - source for reviewers\n\n"
        f"Full project: {browser.FIREFOX_RELEASES.removesuffix('/releases')}\n\n"
        "There is no build step. The files in extension/ are hand-written and packaged unchanged (plain zip).\n\n"
        "The only compiled files are unmodified copies from npm @ffmpeg/core 0.12.10 (dist/umd):\n\n"
        f"{vendor}\nUpstream source and build instructions: https://github.com/ffmpegwasm/ffmpeg.wasm\n", encoding="utf-8")
    return Path(shutil.make_archive(str(Path(tmp) / f"kaynak-{version}"), "zip", folder))


def web_ext(*args, env=None):
    subprocess.run(["npx", "--yes", WEB_EXT, *map(str, args)], check=True, env=env, cwd=tempfile.gettempdir())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--imzali", type=Path)
    parser.add_argument("--denetle", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        signed = args.imzali
        if not signed:
            source, artifacts = Path(tmp) / "Firefox", Path(tmp) / "imzali"
            keys = None if args.denetle else read_keys()
            browser.prepare_firefox(source)
            web_ext("lint", "--source-dir", source, "--self-hosted")
            if args.denetle:
                return
            web_ext("sign", "--source-dir", source, "--artifacts-dir", artifacts, "--channel", "unlisted",
                    "--upload-source-code", source_archive(source, tmp),
                    env={**os.environ, **keys})
            found = list(artifacts.glob("*.xpi"))
            if len(found) != 1:
                raise SystemExit("İmzalı dosya gelmedi. Mozilla geliştirici sayfasından indirip --imzali ile verin.")
            signed = found[0]
        check_signed(signed)
        OUTPUT.parent.mkdir(exist_ok=True)
        if signed.resolve() != OUTPUT.resolve():
            shutil.copyfile(signed, OUTPUT)
    UPDATES.write_text(json.dumps(update_manifest(OUTPUT), indent=2) + "\n", encoding="utf-8")
    print(f"Hazır: {OUTPUT}\nGüncellendi: {UPDATES}")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"web-ext başarısız (çıkış kodu {error.returncode}).") from None
