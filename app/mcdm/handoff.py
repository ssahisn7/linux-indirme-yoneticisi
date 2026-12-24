"""Optional move of finished downloads into a user folder (e.g. a Drive sync folder).

Only completed files are moved and nothing is overwritten. Every file is staged as a ".tmp" file inside the
destination (sync clients ignore it) and published with os.link, which refuses to replace an existing name,
so the monitored folder never sees a partial copy. Sources are removed only after every file is published
and the caller has recorded the new paths.
"""
import os
import re
import shutil
import uuid


def handoff_root(folder):
    # The folder must already exist: if its drive is not mounted, creating it would fill a local folder that never syncs.
    if not os.path.isabs(folder) or not os.path.isdir(folder):
        raise OSError(f"Hedef klasör bulunamadı: {folder}")
    return folder


def pair_split(name):
    """(stem, suffix) of a video or subtitle name. Only a short plain extension is cut, so "Dr. House - S01E01" keeps its dots."""
    stem, suffix = os.path.splitext(name)
    return (stem, suffix) if re.fullmatch(r"\.[A-Za-z0-9]{1,5}", suffix) else (name, "")


def hand_off(sources, folder, commit):
    """Publishes sources into folder under one shared basename, so a video and its SRT stay paired.
    commit(new_paths) records the new locations; if it raises, the published copies are removed and sources stay.
    Returns the sources that could not be removed after a successful move."""
    os.makedirs(folder, exist_ok=True)
    parts = [pair_split(os.path.basename(src)) for src in sources]
    stem = _free_stem(folder, parts[0][0], [suffix for _, suffix in parts])
    targets = [os.path.join(folder, stem + suffix) for _, suffix in parts]
    staged, published = [], []
    try:
        for src, dst in zip(sources, targets):
            tmp = os.path.join(folder, f".handoff-{uuid.uuid4().hex}.tmp")
            staged.append(tmp)
            _stage(src, tmp)
            # shortcut: needs hard links on the destination (ext4, btrfs, NTFS); FAT/exFAT or a mount without them
            # fails here and keeps the source. Upgrade with an O_EXCL copy if such a folder must be supported.
            os.link(tmp, dst)                 # refuses to replace a file that appeared after _free_stem
            published.append(dst)
        commit(targets)
    except Exception:
        for path in published:
            _discard(path)
        raise
    finally:
        for tmp in staged:
            _discard(tmp)
    leftovers = []
    for src in sources:
        try:
            os.remove(src)
        except OSError:
            leftovers.append(src)
    return leftovers


def _free_stem(folder, stem, suffixes):
    base, n = stem, 1
    while any(os.path.lexists(os.path.join(folder, base + suffix)) for suffix in suffixes):
        n += 1
        base = f"{stem} ({n})"
    return base


def _stage(src, tmp):
    try:
        os.link(src, tmp)                 # same filesystem: instant, the source stays where it is
    except OSError:
        shutil.copyfile(src, tmp)         # another filesystem: copy, verified before publishing
        if os.path.getsize(tmp) != os.path.getsize(src):
            raise OSError("Kopya eksik kaldı; kaynak dosya korundu.")


def _discard(path):
    try:
        os.remove(path)
    except OSError:
        pass
