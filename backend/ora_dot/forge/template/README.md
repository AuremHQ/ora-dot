# Forged skill template

One folder per skill Dot forges for itself:

| File | What |
|---|---|
| `skill.json` | Manifest: verb-noun `name` (unique), `description`, `trigger` (keywords + examples), `input_schema` / `output_schema`, `risk_class` (low/medium/high), `permissions` (file roots, domains, shell), `dependencies` (whitelist only, exact `x.y.z` pin). |
| `skill.py` | Exactly one entry: `def run(payload, ctx)`. |
| `test_skill.py` | Mandatory schema-template assertions — never removed. |
| `README.md` | What the skill does, in plain words. |

Registration gates (all must pass, else the skill is not registered):
manifest shape, dependency whitelist + pin, metadata injection scan,
unique name. Routing is two-stage: a cheap keyword filter over all
enabled skills, then full descriptions for the top 5 only.
