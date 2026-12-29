"""Records kept about a production's files: are they named as agreed, and is
every recording that is someone else's on record with its author and licence.

Nothing here reads audio; it needs no extras and no Live.
"""
import csv
import fnmatch
import os
import re
import tempfile

AUDIO_EXTENSIONS = (".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg", ".m4a", ".w64", ".caf")
LOG_NAME = "licence-log.csv"
LOG_FIELDS = ("file", "author", "licence", "source", "note")
# What a licence asks, from most to least in the way of a release.
TERMS = ("non_commercial", "no_derivatives", "unrecognised", "library", "attribution", "free", "own")


def _audio_files(folder, recursive):
    if not isinstance(folder, str) or not os.path.isdir(folder):
        raise ValueError("folder is not a folder that exists: %r" % (folder,))
    found = []
    for root, folders, names in os.walk(folder):
        folders[:] = sorted(name for name in folders if not name.startswith(".")) if recursive else []
        for name in sorted(names):
            if not name.startswith(".") and os.path.splitext(name)[1].lower() in AUDIO_EXTENSIONS:
                found.append(os.path.relpath(os.path.join(root, name), folder))
    return found


def _patterns(value, name, needed):
    if value is None and not needed:
        return []
    if not isinstance(value, (list, tuple)) or (needed and not value) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ValueError("%s must be a list of name patterns such as 'TXR_*' or 'IR_T?'" % name)
    return list(value)


def _fits(name, pattern):
    """A pattern with an extension is held against the whole name, one without against the name before the extension."""
    held = name if os.path.splitext(pattern)[1].lower() in AUDIO_EXTENSIONS else os.path.splitext(name)[0]
    return fnmatch.fnmatchcase(held, pattern)


def check_names(folder, allow, require=None, recursive=False):
    """Hold the audio files of a folder against a naming convention.

    allow: patterns a file's name may have (* is any run of characters, ? any
    one character; capitals count). require: patterns that at least one file
    must have. Returns the files that fit no pattern and the required
    patterns that no file fits."""
    allow, require = _patterns(allow, "allow", True), _patterns(require, "require", False)
    files = _audio_files(folder, recursive)
    unexpected = [path for path in files if not any(_fits(os.path.basename(path), pattern) for pattern in allow)]
    missing = [pattern for pattern in require if not any(_fits(os.path.basename(path), pattern) for path in files)]
    return {"folder": folder, "files": len(files), "passed": not unexpected and not missing, "unexpected": unexpected, "missing": missing}


def _log_path(log):
    if not isinstance(log, str) or not os.path.isabs(log) or not log.lower().endswith(".csv"):
        raise ValueError("the licence log must be an absolute path ending in .csv (got %r)" % (log,))
    return log


def read_licences(log):
    """The entries of a licence log, in the order they stand."""
    log = _log_path(log)
    if not os.path.exists(log):
        return []
    with open(log, newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    if rows and "file" not in rows[0]:
        raise ValueError("%s is not a licence log: its first line must name the columns %s" % (log, ",".join(LOG_FIELDS)))
    return [{field: (row.get(field) or "").strip() for field in LOG_FIELDS} for row in rows if (row.get("file") or "").strip()]


def add_licence(log, file, author, licence, source="", note=""):
    """Put a file's author and licence on record. A file already on record is
    replaced. The log is a CSV file that a spreadsheet opens."""
    log = _log_path(log)
    entry = {"file": file, "author": author, "licence": licence, "source": source, "note": note}
    for field, value in entry.items():
        if not isinstance(value, str) or (field in ("file", "author", "licence") and not value.strip()):
            raise ValueError("%s must be given as text%s" % (field, "" if field in ("source", "note") else " and may not be empty"))
    entry = {field: " ".join(value.split()) for field, value in entry.items()}
    entry["file"] = os.path.basename(entry["file"].replace("\\", "/"))
    if not os.path.isdir(os.path.dirname(log)):
        raise ValueError("the folder of the licence log does not exist: %s" % os.path.dirname(log))
    rows = read_licences(log)
    replaced = any(row["file"] == entry["file"] for row in rows)
    rows = [entry if row["file"] == entry["file"] else row for row in rows] if replaced else rows + [entry]
    handle, temporary = tempfile.mkstemp(suffix=".csv", dir=os.path.dirname(log))
    try:
        with os.fdopen(handle, "w", newline="", encoding="utf-8") as out:
            writer = csv.DictWriter(out, fieldnames=LOG_FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary, log)
    except Exception:
        if os.path.exists(temporary):
            os.remove(temporary)
        raise
    return {"log": log, "entries": len(rows), "replaced": replaced, "entry": entry, "terms": licence_terms(entry["licence"])}


def licence_terms(licence):
    """What a licence asks, read from its name: 'own', 'free', 'attribution',
    'library', 'non_commercial', 'no_derivatives' or 'unrecognised'. A guess
    from the name, to sort a list by: the licence's own text decides."""
    words = re.sub(r"[^a-z0-9]+", " ", str(licence).lower()).split()
    joined = "".join(words)
    if "own" in words:
        return "own"
    if "nc" in words or "noncommercial" in joined:
        return "non_commercial"
    if "nd" in words or "noderiv" in joined:
        return "no_derivatives"
    if "cc0" in words or "publicdomain" in joined or "pd" in words:
        return "free"
    if "library" in words:
        return "library"
    if "by" in words or "attribution" in words:
        return "attribution"
    return "unrecognised"


def check_licences(folder, log=None, recursive=True):
    """Hold the audio files of a folder against its licence log.

    Passes when every file is on record and none carries terms that stand in
    the way of a release: non-commercial, no derivatives (a stretched or
    lowered recording is a derivative), or terms this cannot read. credits
    lists the entries whose licence asks for the author to be named."""
    files = _audio_files(folder, recursive)
    log = os.path.join(os.path.abspath(folder), LOG_NAME) if log is None else log
    rows = {row["file"]: row for row in read_licences(log)}
    names = sorted(set(os.path.basename(path) for path in files))
    report = {"folder": folder, "log": log, "files": len(names), "unlogged": [name for name in names if name not in rows],
              "non_commercial": [], "no_derivatives": [], "unrecognised": [], "library_terms": [], "credits": [],
              "logged_but_not_found": [name for name in rows if name not in names]}
    lists = {"non_commercial": "non_commercial", "no_derivatives": "no_derivatives", "unrecognised": "unrecognised", "library": "library_terms"}
    for name in names:
        row = rows.get(name)
        if row is None:
            continue
        terms = licence_terms(row["licence"])
        if terms in lists:
            report[lists[terms]].append(name)
        if terms in ("attribution", "non_commercial", "no_derivatives"):
            report["credits"].append(", ".join(part for part in ("%s: %s" % (name, row["author"]), row["licence"], row["source"]) if part))
    report["passed"] = not (report["unlogged"] or report["non_commercial"] or report["no_derivatives"] or report["unrecognised"])
    return report
