"""Safe ZIP extraction plugin for the Mark LV / JARVIS plugin system (Windows-first)."""
from __future__ import annotations
import os
import re
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

PLUGIN = {
    "name": "zip_extractor",
    "description": (
        "Extract ZIP archives when the user says extract, unzip, or open a ZIP file. "
        "For requests such as 'extract Felix.zip inside the Felix Files folder', pass zip_name='Felix.zip' "
        "and folder_name='Felix Files'. If the user gives a full archive path, pass it as zip_path. "
        "If no exact path is provided, search common user folders and the named folder on local drives. "
        "Extract to a new folder named after the ZIP beside the archive, unless destination_path is provided. "
        "Never delete the archive or overwrite existing files. Ask the user to clarify if multiple matching ZIPs exist."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "Use 'extract' to extract a ZIP archive."},
            "zip_name": {"type": "STRING", "description": "ZIP filename, e.g. Felix.zip or Felix."},
            "folder_name": {"type": "STRING", "description": "Folder containing the ZIP, e.g. Felix Files. Optional if zip_path is provided."},
            "zip_path": {"type": "STRING", "description": "Full path to the ZIP file, if known."},
            "destination_path": {"type": "STRING", "description": "Optional full path for the extraction folder."}
        },
        "required": ["action"]
    }
}

MAX_FILES = 10000
MAX_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB safety limit
_SKIP_DIRS = {"windows", "program files", "program files (x86)", "$recycle.bin", "system volume information", "appdata", ".git", "node_modules"}


def _log(player, text):
    if player:
        try: player.write_log(f"JARVIS: {text}")
        except Exception: pass


def _normal_zip_name(name: str) -> str:
    name = (name or "").strip().strip('"').strip("'")
    if not name: return ""
    name = Path(name).name
    if not name.lower().endswith(".zip"): name += ".zip"
    return name


def _candidate_roots():
    home = Path.home()
    roots = [home, home / "Desktop", home / "Downloads", home / "Documents", home / "OneDrive"]
    # Search drive roots too, useful for folders stored on D: or another local drive.
    if os.name == "nt":
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            p = Path(f"{letter}:\\")
            if p.exists(): roots.append(p)
    seen = set()
    for root in roots:
        try:
            r = root.resolve()
            key = str(r).lower()
            if key not in seen and r.exists(): seen.add(key); yield r
        except Exception: pass


def _find_archive(zip_name: str, folder_name: str = "") -> Path:
    target = _normal_zip_name(zip_name)
    folder_name = (folder_name or "").strip().strip('"').strip("'")
    if not target:
        raise ValueError("Please tell me the ZIP filename, for example 'extract Felix.zip'.")
    matches = []
    # First try likely exact paths, avoiding a broad full-drive scan when possible.
    for root in _candidate_roots():
        checks = []
        if folder_name:
            checks += [root / folder_name / target, root / folder_name / Path(target).stem / target]
        checks += [root / target]
        for p in checks:
            try:
                if p.is_file() and p.suffix.lower() == ".zip" and p not in matches: matches.append(p.resolve())
            except Exception: pass
    if not matches:
        # Bounded-depth walk; skip system folders. Search is read-only.
        for root in _candidate_roots():
            try:
                for current, dirs, files in os.walk(root):
                    depth = len(Path(current).relative_to(root).parts)
                    dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS and depth < 4]
                    if folder_name and Path(current).name.lower() != folder_name.lower() and depth >= 3:
                        # still search shallow paths; avoid unbounded traversal
                        continue
                    if target.lower() in {f.lower() for f in files}:
                        p = Path(current) / next(f for f in files if f.lower() == target.lower())
                        try:
                            rp = p.resolve()
                            if rp not in matches: matches.append(rp)
                        except Exception: pass
                    if len(matches) > 8: break
            except (PermissionError, OSError): continue
            if len(matches) > 8: break
    if folder_name:
        filtered = [p for p in matches if folder_name.lower() in str(p.parent).lower()]
        if filtered: matches = filtered
    if not matches:
        raise FileNotFoundError(f"I couldn't find {target}" + (f" inside a folder named {folder_name}" if folder_name else "") + ". Please provide the full path or check the filename.")
    if len(matches) > 1:
        listing = " ; ".join(str(p) for p in matches[:5])
        raise ValueError(f"I found more than one matching ZIP file. Please tell me which one to extract: {listing}")
    return matches[0]


def _safe_member_path(destination: Path, member_name: str) -> Path:
    # ZIP uses forward slashes, but reject Windows drive/UNC paths as well.
    name = member_name.replace("\\", "/")
    pp = PurePosixPath(name)
    wp = PureWindowsPath(member_name)
    if pp.is_absolute() or wp.is_absolute() or wp.drive or any(part == ".." for part in pp.parts):
        raise ValueError(f"The ZIP contains an unsafe path ({member_name}); extraction was stopped for safety.")
    out = (destination / Path(*pp.parts)).resolve()
    try: out.relative_to(destination.resolve())
    except ValueError: raise ValueError(f"The ZIP contains a path outside the destination ({member_name}); extraction was stopped.")
    return out


def _extract(archive: Path, destination_text: str = "") -> tuple[Path, int, int]:
    if destination_text.strip():
        destination = Path(os.path.expandvars(os.path.expanduser(destination_text.strip().strip('"')))).resolve()
    else:
        destination = archive.parent / archive.stem
    if destination.exists():
        raise FileExistsError(f"The destination already exists: {destination}. I won't overwrite files. Choose another destination or rename the existing folder.")
    with zipfile.ZipFile(archive, "r") as zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES:
            raise ValueError(f"This ZIP contains {len(infos)} entries, above the safety limit of {MAX_FILES}.")
        total = sum(max(0, i.file_size) for i in infos)
        if total > MAX_UNCOMPRESSED_BYTES:
            raise ValueError("The uncompressed ZIP is larger than the 2 GiB safety limit.")
        # Validate every member before creating/extracting anything.
        for info in infos:
            _safe_member_path(destination, info.filename)
            # Reject Unix symbolic links; don't create links from untrusted archives.
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ValueError(f"This ZIP contains a symbolic link ({info.filename}); extraction stopped for safety.")
        destination.mkdir(parents=True, exist_ok=False)
        try:
            for info in infos:
                out = _safe_member_path(destination, info.filename)
                if info.is_dir():
                    out.mkdir(parents=True, exist_ok=True)
                    continue
                out.parent.mkdir(parents=True, exist_ok=True)
                # exclusive create avoids accidental overwrite
                with zf.open(info, "r") as src, out.open("xb") as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk: break
                        dst.write(chunk)
        except Exception:
            # Don't leave a partial extraction folder after a failure.
            import shutil
            shutil.rmtree(destination, ignore_errors=True)
            raise
    return destination, len(infos), total


def run(parameters: dict, player=None, session_memory=None) -> str:
    p = parameters or {}
    action = str(p.get("action", "extract")).strip().lower()
    if action not in {"extract", "unzip", "extract_zip"}:
        return "Please ask me to extract or unzip a ZIP file."
    try:
        raw_path = str(p.get("zip_path", "") or "").strip().strip('"')
        if raw_path:
            archive = Path(os.path.expandvars(os.path.expanduser(raw_path))).resolve()
            if not archive.is_file() or archive.suffix.lower() != ".zip":
                return f"I couldn't find a ZIP file at {archive}. Please check the path."
        else:
            archive = _find_archive(str(p.get("zip_name", "") or ""), str(p.get("folder_name", "") or ""))
        destination, count, size = _extract(archive, str(p.get("destination_path", "") or ""))
        result = f"Extracted {archive.name} successfully into {destination}. {count} archive entries, {size / (1024*1024):.1f} MB uncompressed. The original ZIP was kept."
        _log(player, result)
        return result
    except FileNotFoundError as e:
        return str(e)
    except zipfile.BadZipFile:
        return "That file is not a valid ZIP archive or it may be damaged. The original file was not changed."
    except Exception as e:
        return f"I couldn't extract the ZIP file: {e}"
