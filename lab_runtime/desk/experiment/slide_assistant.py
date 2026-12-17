"""Slide intent names and the small capture summary the text assistant can see."""
import re

DROP_ACTIONS = {"select drop", "show raman coordinates", "preview approach", "choose drop"}
COLORS = {"blue", "yellow", "clear", "unknown"}


def slide_context(request):
    data = request.get("slide_context")
    if not isinstance(data, dict):
        return None
    drops = []
    candidates = data.get("drops")
    for item in candidates[:60] if isinstance(candidates, list) else []:
        if (isinstance(item, dict) and type(item.get("id")) is int and 0 < item["id"] <= 999
                and isinstance(item.get("color"), str) and item["color"] in COLORS
                and item.get("status") in ("matched", "review")):
            drops.append({k: item[k] for k in ("id", "color", "status")})
    ids = {d["id"] for d in drops}
    selected = data.get("selected")
    pending = data.get("pending")
    return {"has_capture": data.get("has_capture") is True, "analyzed": data.get("analyzed") is True,
            "has_glass": data.get("has_glass") is True, "drops": drops,
            "selected": selected if type(selected) is int and selected in ids else None,
            "pending": pending if isinstance(pending, str) and pending in DROP_ACTIONS else None}


def slide_route(text, context):
    """Handle literal shortcuts and common references even in local-command mode."""
    phrase = " ".join(text.lower().strip().rstrip("?!։.").split())
    phrase = re.sub(r"^(?:please |can you |could you )", "", phrase)
    if re.fullmatch(r"(?:detect|find|identify|locate|show) (?:all )?(?:the )?(?:drops|droplets)(?: on (?:this|the) (?:glass )?slide)?", phrase) or phrase in {"գտիր կաթիլները", "հայտնաբերիր կաթիլները"}:
        return "detect drops", ""
    selector = r"(blue|yellow|clear|unknown|#[1-9]\d{0,2}|[1-9]\d{0,2})"
    match = re.fullmatch(r"(select|choose) (?:the )?(?:drop )?" + selector + r"(?: drop)?", phrase)
    if match:
        return ("select drop" if match[1] == "select" else "choose drop"), match[2].lstrip("#")
    if context and context["pending"]:
        match = re.fullmatch(r"(?:the )?(?:drop )?" + selector + r"(?: (?:one|drop))?", phrase)
        if match:
            return "choose drop", match[1].lstrip("#")
    if phrase in {"move over it", "move above it", "preview approach", "preview the approach", "մոտեցիր ընտրված կաթիլին"}:
        return "preview approach", ""
    if phrase in {"show raman coordinates", "show coordinates", "ցույց տուր ռամանի կոորդինատները"}:
        return "show raman coordinates", ""
    match = re.fullmatch(r"(?:where should the raman head go for|show (?:the )?raman coordinates for) (?:the )?(?:drop )?" + selector + r"(?: drop)?", phrase)
    if match:
        return "show raman coordinates", match[1].lstrip("#")
    return None
