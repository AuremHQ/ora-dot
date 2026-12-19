"""Model generator (F2): ek model call = ek forged-skill draft.

Loop ko generator callable chahiye; asal Dot me ye Ollama adapter se
banta hai. Model ko template shape + Darja1 pabandiyan + pichhli
gate-fail wajah (history) milti hai, aur jawab sirf JSON files dict
hota hai — prose parse karke skill kabhi nahi banti, kharab JSON =
generator_error taxonomy me, loop dobara koshish karta hai.
"""

from __future__ import annotations

import json

from ..house_rules import CORE_RULES

# Nayi skill banane wala bhi core rules ke andar hai (Teji 19:18):
# jo naya bane use bhi khud pata ho — verify karke bolo, task poora
# karo, gap ho to khud banao. Skill ka apna prompt chhota rehta hai,
# par banane wale ka sach ek hi jagah se aata hai.
_SYSTEM = CORE_RULES + """

You write one small Python skill for ORA Dot (Darja1).
Reply with ONLY a JSON object, no prose, with exactly these keys:
"skill.json", "skill.py", "test_skill.py", "README.md" — each a string.

skill.json fields: name (verb-noun lowercase hyphenated), version
"1.0.0", description, trigger {keywords[], examples[]},
input_schema and output_schema ({type:"object", properties:{...},
required:[...]}), risk_class "low", permissions {file_roots:[],
domains:[], shell:false}, dependencies [].

skill.py: exactly one `def run(payload, ctx)` returning a dict that
matches output_schema. Probe payload may lack fields: read payload
with .get(name, default), never payload[name]. Pure computation
only: no os/sys/subprocess/socket/pathlib/urllib/requests imports;
no open/eval/exec/
__import__. At most 400 lines, simple functions.

test_skill.py: must contain output_schema assertions: load skill.json,
call skill.run with a sample payload, assert every required output
field is present.
"""


def make_ollama_generator(adapter):
    """adapter.chat(messages) -> {content} wala generator banao."""

    def generate(prompt: dict) -> dict:
        history = prompt.get("history") or []
        user = f"Gap: {prompt.get('description', '')}\n"
        if history:
            user += ("Previous attempts failed these gates; fix them:\n"
                     + json.dumps(history[-5:]) + "\n")
        user += "Write the skill now. JSON only."
        reply = adapter.chat([
            {"role": "system", "content": _SYSTEM},
            {"role": "user", "content": user},
        ])
        content = str((reply or {}).get("content", "")).strip()
        if content.startswith("```"):
            content = content.strip("`")
            if content.startswith("json"):
                content = content[4:].strip()
        files = json.loads(content)   # kharab JSON = generator_error
        if not isinstance(files, dict):
            raise ValueError("the model did not return a files JSON object")
        return {str(k): str(v) for k, v in files.items()}

    return generate
