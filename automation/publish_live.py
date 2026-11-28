"""Publish approved Live mod builds from the public launcher feed. No source code or credentials in packages."""
import hashlib
import json
import os
import pathlib
import re
import subprocess
import urllib.parse
import urllib.request
import zipfile

import gdown

ROOT = pathlib.Path("release-work")
ROOT.mkdir(exist_ok=True)
ASSETS = ROOT / "assets"
ASSETS.mkdir(exist_ok=True)
REPO = "AmmpeR/Hackheim-Releases"
MOD_ID = "1QYvlQlTzObWtsGIVtmSEaQTa17u-VeDh"
LAUNCHER_ID = "1nsiFdiYc4YOwKs7sUL-7b7vTvcsPepkq"
DLL = "BepInEx/plugins/HackheimMenu/HackheimMenu.dll"
VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
HASH = re.compile(r"[0-9a-f]{64}")
DRY = os.environ.get("DRY_RUN", "true").lower() == "true"

def need(condition, message):
    if not condition:
        raise RuntimeError(message)

def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def gh(*args):
    return subprocess.check_output(["gh", *args], text=True)

def api(path):
    return json.loads(gh("api", "repos/" + REPO + "/" + path))

def fetch_drive(ident, path):
    need(re.fullmatch(r"[A-Za-z0-9_-]+", ident), "Invalid public Drive file ID")
    need(gdown.download(id=ident, output=str(path), quiet=True), "Drive download failed")

def manifest(ident, channel, filename):
    p = ROOT / filename
    fetch_drive(ident, p)
    m = json.loads(p.read_text(encoding="utf-8-sig"))
    need(m.get("channel") == channel, "Unexpected release channel")
    need(VERSION.fullmatch(m["version"]), "Invalid version")
    need(re.fullmatch(r"[a-fA-F0-9]{40}", m["revision"]), "Invalid source revision")
    need(HASH.fullmatch(m["sha256"].lower()), "Invalid archive digest")
    return m

def archive(m, path):
    u = urllib.parse.urlparse(m["downloadUrl"])
    need(u.scheme == "https" and u.netloc == "drive.google.com", "Unexpected download host")
    ident = urllib.parse.parse_qs(u.query)["id"][0]
    fetch_drive(ident, path)
    need(path.stat().st_size == int(m["sizeBytes"]), "Archive size mismatch")
    need(sha(path) == m["sha256"].lower(), "Archive digest mismatch")

def dll_bytes(path):
    with zipfile.ZipFile(path) as z:
        need(z.testzip() is None, "Damaged mod archive")
        names = {n.replace(chr(92), "/"): n for n in z.namelist() if not n.endswith("/")}
        need(set(names) == {DLL}, "Unexpected mod archive contents")
        return z.read(names[DLL])

def clean_notes(m, key):
    s = str(m.get(key, "")).strip()
    need(bool(s), "Missing bilingual release notes")
    need(not re.search(r"\btest\b|тестов|закрыт\w* верси", s, re.I), "Non-public release notes")
    need("Рџ" not in s and "РЎ" not in s and "вЂ" not in s, "Invalid release notes encoding")
    return s

def previous_assets(release):
    return {a["name"]: a for a in release["assets"]}

def old_download(release, name):
    a = previous_assets(release)[name]
    p = ASSETS / name
    gh("release", "download", release["tag_name"], "--repo", REPO,
       "--pattern", name, "--dir", str(ASSETS))
    need(a["digest"] == "sha256:" + sha(p) and a["size"] == p.stat().st_size,
         "Existing launcher asset digest mismatch")
    return p

def output(name, value):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
        f.write(name + "=" + str(value) + "\n")

def main():
    need(os.environ["GITHUB_REPOSITORY"] == REPO, "Unexpected repository")
    m = manifest(MOD_ID, "release", "mod-manifest.json")
    l = manifest(LAUNCHER_ID, "launcher-release", "launcher-manifest.json")
    v, lv = m["version"], l["version"]
    need(int(v.split(".")[2]) <= 9, "Live patch number must be 0–9")
    for key, actual in [("APPROVED_VERSION", v), ("APPROVED_SHA256", m["sha256"].lower())]:
        value = os.environ.get(key, "").strip().lower()
        need(DRY or bool(value), "Explicit approval required: " + key)
        need(not value or value == actual, "Approved build does not match Live manifest")
    need(re.fullmatch(r"Hackheim_Menu_RELEASE_" + re.escape(v) + r"(?:_hotfix\d+)?\.zip", m["file"]), "Unexpected Live filename")
    mod = ASSETS / ("Hackheim_Menu_" + v + "_Manual.zip")
    archive(m, mod)
    dll = dll_bytes(mod)
    need(hashlib.sha256(dll).hexdigest() == m["dllSha256"].lower(), "DLL digest mismatch")
    prior = api("releases/latest")
    need(not prior["draft"] and not prior["prerelease"], "Previous release is not stable")
    old = previous_assets(prior)
    old_mod = next(n for n in old if re.fullmatch(r"Hackheim_Menu_\d+\.\d+\.\d+_Manual\.zip", n))
    old_v = old_mod.removeprefix("Hackheim_Menu_").removesuffix("_Manual.zip")
    def version_tuple(x):
        return tuple(map(int, x.split(".")))
    need(version_tuple(v) >= version_tuple(old_v), "Refusing downgrade")
    need(v != old_v or old[old_mod]["digest"] == "sha256:" + sha(mod),
         "Same-version hotfix needs explicit separate replacement")
    portable_name = f"HackheimLauncher_{lv}_Portable.zip"
    setup_name = f"HackheimLauncher_{lv}_Setup.exe"
    need(l["file"] == portable_name, "Unexpected launcher archive filename")
    need(portable_name in old and setup_name in old,
         "New launcher needs its verified Setup and Portable assets; stop rather than mix versions")
    portable = old_download(prior, portable_name)
    old_download(prior, setup_name)
    need(sha(portable) == l["sha256"].lower(), "Launcher feed and public release differ")
    with zipfile.ZipFile(portable) as z:
        names = {n.replace(chr(92), "/").lower() for n in z.namelist()}
        need("launcher-live.flag" in names and "portable.flag" in names, "Missing Live Portable markers")
        need(not any(n.endswith("portable-test.flag") for n in names), "Wrong launcher variant")
    # Use the known published package as a metadata and artwork template.
    template = ROOT / "template.zip"
    # The canonical package CDN avoids the web upload page's bot protection.
    urls = [
        "https://gcdn.thunderstore.io/live/repository/packages/AmmpeR-HackheimMenu-1.4.8.zip",
        "https://thunderstore.io/package/download/AmmpeR/HackheimMenu/1.4.8/",
    ]
    for url in urls:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "HackheimReleaseAutomation/1.0"})
            with urllib.request.urlopen(request, timeout=60) as response:
                template.write_bytes(response.read(5_000_001))
            if zipfile.is_zipfile(template):
                break
        except (OSError, ValueError) as e:
            print("Template retrieval failed:", type(e).__name__)
    need(template.exists() and zipfile.is_zipfile(template), "Public Thunderstore template unavailable")
    need(template.stat().st_size <= 5_000_000, "Unexpected template size")
    with zipfile.ZipFile(template) as z:
        meta = json.loads(z.read("manifest.json"))
        need(meta["name"] == "HackheimMenu" and meta["version_number"] == "1.4.8", "Incorrect template")
        meta["version_number"] = v
        meta["website_url"] = "https://github.com/" + REPO
        readme = z.read("README.md").decode("utf-8-sig")
        history = z.read("CHANGELOG.md").decode("utf-8-sig")
        icon = z.read("icon.png")
    en, ru = clean_notes(m, "notesEn"), clean_notes(m, "notes")
    if v != "1.4.8":
        readme = re.sub(r"(?ms)^## What's new in .*?(?=^## |\Z)", "## Latest Live release\n\nSee CHANGELOG.md for the current release notes.\n\n", readme)
        history = f"# Hackheim Menu — Live changelog\n\n## {v} — Live\n\n{en}\n\n### Русский\n\n{ru}\n\n" + history
    package = ROOT / f"AmmpeR-HackheimMenu-{v}.zip"
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in {"manifest.json": json.dumps(meta, ensure_ascii=False, indent=2),
                           "README.md": readme, "CHANGELOG.md": history,
                           "icon.png": icon, "plugins/HackheimMenu.dll": dll}.items():
            z.writestr(name, data)
    with zipfile.ZipFile(package) as z:
        need(z.testzip() is None and hashlib.sha256(z.read("plugins/HackheimMenu.dll")).hexdigest() == m["dllSha256"].lower(), "Package verification failed")
    (ASSETS / "SHA256SUMS.txt").write_text("".join(f"{sha(p)}  {p.name}\n" for p in sorted(ASSETS.iterdir())), encoding="utf-8")
    notes = ROOT / "notes.md"
    notes.write_text(f"""[English](#english) · [Русский](#русский)

[Project overview / Описание проекта](https://github.com/{REPO}#readme)

## English

{en}

Launcher: {lv}.

### Installation
- Manual: install compatible BepInEx 5, extract into Valheim, press F1 in-game.
- Setup: run the Windows installer.
- Portable: extract into a separate folder and run HackheimLauncher.exe.
- Close Valheim before updating; remove duplicate DLLs.

---

## Русский

{ru}

Лаунчер: {lv}.

### Установка
- Manual: установите совместимый BepInEx 5, распакуйте в папку Valheim, нажмите F1 в игре.
- Setup: запустите установщик Windows.
- Portable: распакуйте в отдельную папку и запустите HackheimLauncher.exe.
- Перед обновлением закройте игру; не оставляйте дубликаты DLL.
""", encoding="utf-8")
    output("version", v)
    output("package", package)
    output("manual", mod)
    output("tag", "hackheim-menu-v" + v)
    print("Verified public mod", v, sha(mod), "and launcher", lv)
    print("Prepared Thunderstore package", package, sha(package))
    if DRY:
        print("Dry run: no publication or replacement performed.")
        return
    tag = "hackheim-menu-v" + v
    if v == old_v:
        need(prior["tag_name"] == tag, "Unexpected existing release tag")
        print("Already published on GitHub; continuing only to explicitly enabled mirrors.")
        return
    major, minor, patch = version_tuple(old_v)
    expected = (major, minor, patch + 1) if patch < 9 else (major, minor + 1, 0)
    need(version_tuple(v) == expected, "Unexpected Live version increment")
    # Re-read feed before public writes to prevent a race with newer releases.
    current = manifest(MOD_ID, "release", "recheck.json")
    need(current["revision"] == m["revision"] and current["sha256"] == m["sha256"], "Live feed changed")
    gh("release", "create", tag, "--repo", REPO, "--draft", "--target", "main",
       "--title", f"Hackheim Live — Menu {v} / Launcher {lv}", "--notes-file", str(notes))
    gh("release", "upload", tag, *map(str, ASSETS.iterdir()), "--repo", REPO)
    drafts = json.loads(gh("api", "repos/" + REPO + "/releases?per_page=100"))
    draft = next(r for r in drafts if r["tag_name"] == tag)
    expected_assets = {p.name: (p.stat().st_size, "sha256:" + sha(p)) for p in ASSETS.iterdir()}
    need({a["name"]: (a["size"], a["digest"]) for a in draft["assets"]} == expected_assets, "GitHub uploaded asset verification failed")
    gh("api", "--method", "PATCH", f"repos/{REPO}/releases/{draft['id']}", "-F", "draft=false", "-f", "make_latest=true")
    need(api("releases/latest")["id"] == draft["id"], "Latest release verification failed")
    print("Published", draft["html_url"])

if __name__ == "__main__":
    main()
