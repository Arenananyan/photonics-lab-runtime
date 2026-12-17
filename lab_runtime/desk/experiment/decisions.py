"""The JSON contract for a model's experiment decision."""
import json


def decision_schema(properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def parse_decision(content, properties, *, message_limit=600):
    decision = json.loads(content)
    if not isinstance(decision, dict) or decision.keys() != properties.keys():
        raise ValueError("Unexpected decision fields.")
    for name, schema in properties.items():
        value = decision[name]
        if not isinstance(value, str) or ("enum" in schema and value not in schema["enum"]):
            raise ValueError("Unexpected decision value.")
    message = decision["message"].strip()
    if not message:
        raise ValueError("The decision requires a message.")
    decision["message"] = message[:message_limit]
    return decision
