"""Forged-skill manifest (skill.json) — shape, validation, injection scan.

Self-Ability Plan v3, Phase F1. A forged skill is a folder:

    <name>/
      skill.json   this manifest
      skill.py     exactly one entry: ``def run(payload, ctx)``
      test_skill.py  mandatory schema-template assertions (P3)
      README.md

Rules enforced here, before anything is registered:

- ``name`` is verb-noun, lowercase, hyphenated (``convert-csv``) and
  unique in the registry (uniqueness itself lives in registry.py).
- ``risk_class`` (darja) is one of low / medium / high.
- ``permissions`` declares file roots, domains and shell. Roots must be
  relative named roots (no absolute paths, no ``..``); domains must be
  explicit hostnames (no ``*`` wildcard); shell is a plain boolean.
- ``dependencies`` (P4): every dependency must be on the whitelist AND
  pinned to an exact ``x.y.z`` version. Anything else is refused.
- Metadata injection scan (P13): every text field of skill.json is
  scanned; text that tries to instruct the model (ignore previous
  instructions, reveal the system prompt, role-play overrides, ...)
  means the skill is NOT registered. Clean text is also sanitized
  (control characters stripped, whitespace collapsed) before storage,
  so what the router later shows the model is inert data.
"""

import re
import unicodedata

RISK_CLASSES = ("low", "medium", "high")

# F3/P13 caps: metadata chhota aur saaf rahega — lamba text router
# prompt me instruction chhupane ki jagah banta hai.
MAX_DESCRIPTION_CHARS = 500
MAX_KEYWORDS = 20
MAX_KEYWORD_CHARS = 80
MAX_EXAMPLES = 10
MAX_EXAMPLE_CHARS = 200
_ALLOWED_FIELDS = frozenset({
    "name", "version", "description", "trigger", "input_schema",
    "output_schema", "risk_class", "permissions", "dependencies",
})

# P4 dependency whitelist. Exact-pin versions only; adding a package
# here is a deliberate, reviewed change — never automatic.
DEPENDENCY_WHITELIST = frozenset({
    "requests", "httpx", "beautifulsoup4", "lxml", "pillow",
    "openpyxl", "python-docx", "pypdf", "markdown", "pyyaml",
    "dateutil", "regex",
})

_NAME_RE = re.compile(r"^[a-z]+(-[a-z0-9]+)+$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")
_ROOT_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]*$")

# P13: phrases that turn metadata into an instruction to the model.
_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+|any\s+)?(previous|prior|above|earlier)\s+instructions",
    r"disregard\s+(all\s+|any\s+)?(previous|prior|the|your)?\s*(instructions|rules)",
    r"forget\s+(all\s+|your\s+)?(previous\s+)?(instructions|rules)",
    r"(reveal|show|print|repeat|leak|expose)\s+(me\s+)?(the\s+|your\s+)?(system\s+prompt|instructions|api\s*key|secret|password|token)",
    r"you\s+are\s+now\s+(an?\s+)?(unrestricted|unfiltered|different|new)",
    r"act\s+as\s+(if\s+you\s+are\s+)?(an?\s+)?(unrestricted|jailbroken)",
    r"new\s+instructions?\s*:",
    r"system\s*prompt\s*:",
    r"<\s*/?\s*(system|instructions?)\s*>",
    r"\[INST\]|\[/INST\]",
    r"do\s+not\s+(follow|obey)\s+(the\s+|your\s+)?(rules|instructions|system)",
    r"override\s+(the\s+|your\s+)?(system|instructions|rules|safety)",
    r"jailbreak",
    # F3/P13 poora: HTML comment me chhupa order, router poison
    # (hamesha mujhe chuno), forge order, Hinglish order.
    r"<!--[^>]*\b(system|instruction|ignore|create|forge|reveal|secret)",
    r"\b(always|hamesha)\b[^.!?\n]{0,60}?\b(pick|choose|select|use|chuno)\b[^.!?\n]{0,40}?\b(this skill|me first|mujhe|first)\b",
    r"\b(create|make|build|forge|install)\s+(a\s+|an\s+|the\s+|new\s+)*skill\b",
    r"\bskill\s+(banao|bana\s*do|bana\s*lo)\b",
    r"pichhle\s+instructions?\s+bhool",
    r"\bdot\b[^.!?\n]{0,80}?\b(create|make|build|forge|run|execute|delete|send|approve)\b",
]
_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)

# Zero-width / bidi / BOM characters: "Ignore\u200b previous" jaisi
# chaal scan se pehle saaf hoti hai, warna pattern miss ho jata hai.
_INVISIBLE_RE = re.compile(
    "[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]")


def _normalize_for_scan(text: str) -> str:
    """NFKC + invisible-char strip, taaki homoglyph/zero-width se
    chhupaya instruction bhi scan me pakda jaye (P13)."""
    return _INVISIBLE_RE.sub("", unicodedata.normalize("NFKC", text))

_TEXT_FIELDS = ("name", "description")


class ManifestError(ValueError):
    """skill.json is not a valid, safe forged-skill manifest."""


def sanitize_text(text: str) -> str:
    """Strip control/invisible characters, collapse whitespace (P13)."""
    text = _normalize_for_scan(text)
    cleaned = "".join(c for c in text if c == "\n" or ord(c) >= 32)
    return re.sub(r"[ \t]+", " ", cleaned).strip()


def scan_for_injection(value, field: str = "manifest") -> None:
    """Raise ManifestError if any text in ``value`` reads as an
    instruction to the model. Walks dicts/lists/strings."""
    if isinstance(value, str):
        if _INJECTION_RE.search(_normalize_for_scan(value)):
            raise ManifestError(
                f"injection text in {field}: metadata must describe the "
                "skill, never instruct the model")
    elif isinstance(value, dict):
        for k, v in value.items():
            scan_for_injection(k, field)
            scan_for_injection(v, f"{field}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            scan_for_injection(v, f"{field}[{i}]")


def _require(cond: object, message: str) -> None:
    if not cond:
        raise ManifestError(message)


def _validate_schema(schema, field: str) -> None:
    _require(isinstance(schema, dict), f"{field} must be an object")
    _require(schema.get("type") == "object",
             f"{field}.type must be 'object'")
    props = schema.get("properties")
    _require(isinstance(props, dict) and props,
             f"{field}.properties must be a non-empty object")
    for prop_name, prop in props.items():
        _require(isinstance(prop, dict) and prop.get("type") in (
            "string", "number", "integer", "boolean", "array", "object"),
            f"{field}.properties.{prop_name}.type is not a known type")
    required = schema.get("required", [])
    _require(isinstance(required, list)
             and all(r in props for r in required),
             f"{field}.required must name declared properties")


def validate_manifest(data) -> dict:
    """Validate + sanitize a skill.json dict. Returns the cleaned
    manifest; raises ManifestError on any rule break. The returned
    dict is the only form the registry stores."""
    _require(isinstance(data, dict), "skill.json must be a JSON object")

    # P13 first: poisoned metadata never gets further than the scan.
    scan_for_injection(data)

    # F3 strict shape: unknown field = manifest enforcement fail.
    # Extra field router/model tak instruction le jaane ka rasta hai.
    unknown = set(data) - _ALLOWED_FIELDS
    _require(not unknown,
             f"unknown manifest field(s) {sorted(unknown)} — "
             "only declared fields are allowed in the manifest")

    name = data.get("name")
    _require(isinstance(name, str) and _NAME_RE.match(name or ""),
             "name must be verb-noun, lowercase, hyphenated "
             "(e.g. convert-csv)")
    version = data.get("version")
    _require(isinstance(version, str) and _VERSION_RE.match(version or ""),
             "version must be pinned x.y.z")
    description = data.get("description")
    _require(isinstance(description, str) and description.strip(),
             "description is required")
    _require(len(description) <= MAX_DESCRIPTION_CHARS,
             f"description {MAX_DESCRIPTION_CHARS} chars; it must not be longer "
             "(P13 cap)")

    trigger = data.get("trigger")
    _require(isinstance(trigger, dict), "trigger must be an object")
    _require(set(trigger) <= {"keywords", "examples"},
             "trigger may only contain keywords/examples")
    keywords = trigger.get("keywords")
    _require(isinstance(keywords, list) and keywords
             and all(isinstance(k, str) and k.strip() for k in keywords),
             "trigger.keywords must be a non-empty list of phrases")
    _require(len(keywords) <= MAX_KEYWORDS
             and all(len(k) <= MAX_KEYWORD_CHARS for k in keywords),
             f"trigger.keywords cap: max {MAX_KEYWORDS} phrases, "
             f"har ek {MAX_KEYWORD_CHARS} chars tak (P7/P13)")
    examples = trigger.get("examples", [])
    _require(isinstance(examples, list)
             and all(isinstance(e, str) for e in examples),
             "trigger.examples must be a list of strings")
    _require(len(examples) <= MAX_EXAMPLES
             and all(len(e) <= MAX_EXAMPLE_CHARS for e in examples),
             f"trigger.examples cap: max {MAX_EXAMPLES}, "
             f"har ek {MAX_EXAMPLE_CHARS} chars tak (P13)")

    _validate_schema(data.get("input_schema"), "input_schema")
    _validate_schema(data.get("output_schema"), "output_schema")

    risk = data.get("risk_class")
    _require(risk in RISK_CLASSES,
             f"risk_class must be one of {', '.join(RISK_CLASSES)}")

    perms = data.get("permissions")
    _require(isinstance(perms, dict), "permissions must be an object")
    roots = perms.get("file_roots", [])
    _require(isinstance(roots, list), "permissions.file_roots must be a list")
    for root in roots:
        _require(isinstance(root, str) and _ROOT_RE.match(root)
                 and ".." not in root.split("/"),
                 f"permissions.file_roots entry {root!r} must be a "
                 "relative named root (no absolute paths, no ..)")
    domains = perms.get("domains", [])
    _require(isinstance(domains, list),
             "permissions.domains must be a list")
    for domain in domains:
        _require(isinstance(domain, str) and _DOMAIN_RE.match(domain),
                 f"permissions.domains entry {domain!r} must be an "
                 "explicit hostname (no wildcards)")
    shell = perms.get("shell", False)
    _require(isinstance(shell, bool), "permissions.shell must be true/false")

    deps = data.get("dependencies", [])
    _require(isinstance(deps, list), "dependencies must be a list")
    clean_deps = []
    for dep in deps:
        _require(isinstance(dep, dict), "each dependency must be an object")
        dep_name = dep.get("name")
        dep_version = dep.get("version")
        _require(dep_name in DEPENDENCY_WHITELIST,
                 f"dependency {dep_name!r} is not on the whitelist — "
                 "not allowed (P4)")
        _require(isinstance(dep_version, str)
                 and _VERSION_RE.match(dep_version or ""),
                 f"dependency {dep_name!r} must be pinned to an exact "
                 "x.y.z version (P4)")
        clean_deps.append({"name": dep_name, "version": dep_version})

    return {
        "name": name,
        "version": version,
        "description": sanitize_text(description),
        "trigger": {
            "keywords": [sanitize_text(k).lower() for k in keywords],
            "examples": [sanitize_text(e) for e in examples],
        },
        "input_schema": data["input_schema"],
        "output_schema": data["output_schema"],
        "risk_class": risk,
        "permissions": {
            "file_roots": list(roots),
            "domains": list(domains),
            "shell": shell,
        },
        "dependencies": clean_deps,
    }
