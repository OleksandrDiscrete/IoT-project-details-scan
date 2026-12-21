import json
from typing import Any

import httpx

from app.core.config import settings

AUDIT_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "readiness_status": {
            "type": "string",
            "enum": ["ready", "needs_attention", "incomplete"],
        },
        "gaps": {
            "type": "array",
            "items": {"type": "string"},
        },
        "measurement_risks": {
            "type": "array",
            "items": {"type": "string"},
        },
        "recommendations": {
            "type": "array",
            "items": {"type": "string"},
        },
    },
    "required": [
        "summary",
        "readiness_status",
        "gaps",
        "measurement_risks",
        "recommendations",
    ],
}


def build_audit_prompt(context: dict[str, Any]) -> str:
    context_json = json.dumps(context, ensure_ascii=False, indent=2)
    return (
        "Ти — інженер-аудитор системи доказової бази випробувань електронних виробів ProofBase.\n"
        "Проаналізуй наведені нижче дані випробувань (протокол, контрольний перелік вимог, "
        "покриття, вимірювання ESP32 та докази) і вияви прогалини або ризики.\n"
        "Вигадувати факти, яких немає у вхідних даних, заборонено.\n\n"
        "Поверни відповідь ВИКЛЮЧНО українською мовою у вигляді JSON-об'єкта "
        "з такими ключами:\n"
        '- "summary": короткий підсумок стану випробувань (1-2 речення);\n'
        '- "readiness_status": одне зі значень "ready", "needs_attention" або "incomplete";\n'
        '- "gaps": масив рядків із відсутніми, непідтвердженими або відхиленими вимогами;\n'
        '- "measurement_risks": масив рядків про виходи за межі та непідписані вимірювання;\n'
        '- "recommendations": масив конкретних дій для інженера або рецензента.\n\n'
        "ОБОВ'ЯЗКОВІ ПРАВИЛА ТОЧНОСТІ:\n"
        "- Вважати вихід за межі дозволено ТІЛЬКИ якщо є записи у `temp_violations` або `current_violations`.\n"
        "- Якщо `current_out_of_limits` дорівнює false і `current_violations` порожній, ЗАБОРОНЕНО писати, що струм перевищує ліміт.\n"
        "- Не пиши шаблонне 'температури та струму', якщо порушено лише один параметр.\n\n"

        f"Вхідні дані:\n{context_json}"
    )


async def run_ollama_review(prompt: str) -> tuple[str, str, dict[str, Any]]:
    model_name = settings.OLLAMA_MODEL
    payload = {
        "model": model_name,
        "prompt": prompt,
        "format": AUDIT_RESPONSE_SCHEMA,
        "stream": False,
        "options": {
            "temperature": 0.2,
            "num_predict": 768,
        },
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.post(
            f"{settings.OLLAMA_BASE_URL}/api/generate",
            json=payload,
        )
        response.raise_for_status()
        data = response.json()

    raw_text = (data.get("response") or "").strip()
    try:
        parsed = json.loads(raw_text)
        if not isinstance(parsed, dict):
            parsed = {"result": parsed}
        elif not parsed:
            parsed = {
                "raw_response": raw_text,
                "empty_response": True,
                "done_reason": data.get("done_reason"),
            }
    except json.JSONDecodeError:
        parsed = {
            "raw_response": raw_text,
            "parse_error": True,
            "done_reason": data.get("done_reason"),
        }

    normalized_json = json.dumps(parsed, ensure_ascii=False)
    return model_name, normalized_json, parsed
