"""Read the project's committed ADR index metadata.

The project memory is data, not trusted configuration. This module deliberately parses only the
small, one-line frontmatter fields needed by hooks and ignores symlinks and malformed IDs.
"""

import os
import re
from urllib.parse import quote


ADR_ID = re.compile(r"^adr-\d{8}-\d{3}$")
MAX_FRONTMATTER_CHARS = 2000


def parse_frontmatter(text):
    """Return simple one-line frontmatter fields, tolerating legacy missing delimiters."""
    lines = text.splitlines()
    if not lines:
        return {}
    opening = lines[0].lstrip("\ufeff").strip() == "---"
    fields = {}
    for line in lines[1:] if opening else lines:
        if line.strip() == "---":
            if opening:
                return fields
        if line.startswith("## ") or (not opening and line.startswith("```")):
            break
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_-]*):\s*(.*?)\s*$", line)
        if match:
            fields[match.group(1)] = match.group(2)
    # Preserve the old reflection parser's tolerance for an incomplete/truncated header. A valid
    # field near the beginning remains useful even when the closing delimiter is beyond the read cap.
    return fields


def scalar(value):
    """Normalize a scalar, recognizing YAML comments only outside quotes and after whitespace."""
    value = value.strip()
    if value.startswith(("\"", "'")):
        quote_char = value[0]
        for index in range(1, len(value)):
            if value[index] == quote_char and value[index - 1] != "\\":
                value = value[1:index]
                break
        else:
            value = value[1:]
        return value.strip()
    for index, char in enumerate(value):
        if char == "#" and (index == 0 or value[index - 1].isspace()):
            value = value[:index].strip()
            break
    return value.strip()


def inline_list(value):
    """Parse the schema's one-line ``[a, b]`` list. Other YAML list forms are ignored."""
    value = value.split("#", 1)[0].strip()
    match = re.fullmatch(r"\[(.*?)\]", value)
    if not match:
        return []
    return [scalar(item) for item in match.group(1).split(",") if scalar(item)]


def is_decision(frontmatter):
    return scalar(frontmatter.get("type", "")).lower() == "decision"


def load_decisions(memory_dir):
    """Read valid decision ADRs in ``memory_dir/decisions``; never follow symlinked files."""
    memory_root = os.path.realpath(memory_dir)
    decision_dir = os.path.join(memory_dir, "decisions")
    real_decision_dir = os.path.realpath(decision_dir)
    try:
        if os.path.commonpath((memory_root, real_decision_dir)) != memory_root:
            return []
        entries = list(os.scandir(real_decision_dir))
    except (OSError, ValueError):
        return []

    records = []
    for entry in entries:
        filename = entry.name
        if (not filename.endswith(".md") or filename == "README.md"
                or "EXAMPLE" in filename.upper() or entry.is_symlink()):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            with open(entry.path, encoding="utf-8") as source:
                text = source.read(MAX_FRONTMATTER_CHARS)
            stat = entry.stat(follow_symlinks=False)
        except (OSError, UnicodeError):
            continue

        fields = parse_frontmatter(text)
        if not is_decision(fields):
            continue
        adr_id = scalar(fields.get("id", ""))
        if not ADR_ID.fullmatch(adr_id):
            adr_id = ""
        status = scalar(fields.get("status", "active")).lower() or "active"
        records.append({
            "id": adr_id,
            "name": scalar(fields.get("name", "")) or filename[:-3],
            "description": scalar(fields.get("description", "")),
            "chain": scalar(fields.get("chain", "")),
            "keywords": scalar(fields.get("keywords", "")),
            "status": status,
            "supersedes": [value for value in inline_list(fields.get("supersedes", ""))
                           if ADR_ID.fullmatch(value)],
            "relpath": f"decisions/{filename}",
            "mtime": stat.st_mtime,
        })
    return records


def superseded_by(records):
    """Map each replaced ADR ID to active ADR records that replace it."""
    by_id = {}
    duplicate_ids = set()
    for record in records:
        if ADR_ID.fullmatch(record["id"]):
            if record["id"] in by_id:
                duplicate_ids.add(record["id"])
            else:
                by_id[record["id"]] = record
    for duplicate_id in duplicate_ids:
        by_id.pop(duplicate_id, None)
    result = {}
    for record in records:
        if (record["status"] != "active" or not ADR_ID.fullmatch(record["id"])
                or record["id"] in duplicate_ids):
            continue
        for old_id in record["supersedes"]:
            old = by_id.get(old_id)
            if (old and old["status"] == "active" and old_id != record["id"] and record["chain"]
                    and record["chain"] == old["chain"]):
                result.setdefault(old_id, []).append(record)
    for replacements in result.values():
        replacements.sort(key=lambda record: record["id"])
    return result


def superseded_note(record, replacement_map):
    """Return a concise, linked status note for one replaced ADR, or an empty string."""
    replacements = replacement_map.get(record.get("id", ""), [])
    if not replacements:
        return ""
    links = [f"[{record['id']}]({quote(record['relpath'], safe='/._-')})"
             for record in replacements[:5]]
    extra = len(replacements) - len(links)
    if extra:
        links.append(f"and {extra} more")
    return "[superseded] Replaced by " + ", ".join(links) + ". This status is derived; the ADR file is unchanged.\n"
