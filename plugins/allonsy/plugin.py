# plugins/allonsy/plugin.py - Abra Allonsy Plugin
# Faithful port of allonsy roles, Tier-1 invariants, Tier-2 trigger expansion,
# and interactive role configuration menu (Chai Python 3.12, no external deps).

import json

DEFAULT_ROLE_MODELS = {
    "implementer": [
        {"id": "Gemini 4 Neon"},
        {"id": "DeepSeek V4.1 Flash 1214"},
    ],
    "reviewer": [
        {"id": "Gemini 4 Hydrogen"},
    ],
    "problemSolver": [
        {"id": "Gemini 4 Carbon"},
    ],
}

ROLE_KEYS = ["implementer", "reviewer", "problemSolver"]

ROLE_META = {
    "implementer": {
        "key": "implementer",
        "label": "Implementer",
        "summary": "Primary implementers (peer-review each other when multiple)",
        "description": "Models used for implementation, swarming, and mutual code review.",
    },
    "reviewer": {
        "key": "reviewer",
        "label": "Reviewer",
        "summary": "Primary adversarial reviewer & rubber-duck",
        "description": "Models used as the primary adversarial reviewer and sanity check.",
    },
    "problemSolver": {
        "key": "problemSolver",
        "label": "Problem-Solver",
        "summary": "Hardcore adversarial reviewer (exceptional cases)",
        "description": "Heavyweight models reserved for exceptional cases and deep escalations.",
    },
}

DEFAULT_ALL_TRIGGER = "carte blanche!"
DEFAULT_TRIGGER = "allons-y!"

COMMANDS = ["/allonsy", "/roles"]


# ============================================================================
# Role model normalization & formatting
# ============================================================================

def clone_role_model_list(models):
    result = []
    for model in models:
        if not isinstance(model, dict):
            continue
        item = {"id": model["id"]}
        if model.get("name"):
            item["name"] = model["name"]
        result.append(item)
    return result


def clone_role_models(roles):
    result = {}
    for key in ROLE_KEYS:
        result[key] = clone_role_model_list(roles[key])
    return result


def split_model_variant(model_id):
    if not isinstance(model_id, str):
        return "", ""
    idx = -1
    i = len(model_id) - 1
    while i >= 0:
        if model_id[i] == "#":
            idx = i
            break
        i = i - 1
    if idx <= 0 or idx == len(model_id) - 1:
        return model_id, ""
    return model_id[:idx], model_id[idx + 1:]


def with_model_variant(model_id, variant):
    base_id = split_model_variant(model_id)[0]
    trimmed = variant.strip() if isinstance(variant, str) else ""
    if len(trimmed) > 0:
        return base_id + "#" + trimmed
    return base_id


def normalize_role_model(inp):
    if isinstance(inp, str):
        model_id = inp.strip()
        if len(model_id) > 0:
            return {"id": model_id}
        return None
    if not isinstance(inp, dict):
        return None
    raw_id = inp.get("id")
    if not isinstance(raw_id, str):
        return None
    model_id = raw_id.strip()
    if len(model_id) == 0:
        return None
    raw_name = inp.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if len(name) > 0 and name != model_id:
        return {"id": model_id, "name": name}
    return {"id": model_id}


def normalize_role_model_list(inp):
    if isinstance(inp, list):
        items = inp
    elif inp is None:
        items = []
    else:
        items = [inp]
    seen = {}
    result = []
    for item in items:
        model = normalize_role_model(item)
        if model is None:
            continue
        key = model["id"].lower()
        if key in seen:
            continue
        seen[key] = True
        result.append(model)
    return result


def has_role_field(record, key):
    if key in record:
        return True
    if key == "problemSolver":
        if "problem_solver" in record:
            return True
        if "problem-solver" in record:
            return True
    return False


def read_role_field(record, key):
    if key in record:
        return record[key]
    if key == "problemSolver":
        if "problem_solver" in record:
            return record["problem_solver"]
        if "problem-solver" in record:
            return record["problem-solver"]
    return None


def normalize_role_models(inp, fallback=None):
    if fallback is None:
        fallback = DEFAULT_ROLE_MODELS
    if not isinstance(inp, dict):
        return clone_role_models(fallback)
    result = {}
    for key in ROLE_KEYS:
        if has_role_field(inp, key):
            result[key] = normalize_role_model_list(read_role_field(inp, key))
        else:
            result[key] = clone_role_model_list(fallback[key])
    return result


def role_models_equal(left, right):
    for key in ROLE_KEYS:
        a = left[key]
        b = right[key]
        if len(a) != len(b):
            return False
        i = 0
        while i < len(a):
            if a[i]["id"] != b[i]["id"]:
                return False
            if a[i].get("name") != b[i].get("name"):
                return False
            i = i + 1
    return True


def format_role_model(model):
    name = model.get("name")
    if name and name != model["id"]:
        return name + " `" + model["id"] + "`"
    return model["id"]


def format_role_model_list(models):
    formatted = []
    for model in models:
        formatted.append(format_role_model(model))
    n = len(formatted)
    if n == 0:
        return None
    if n == 1:
        return formatted[0]
    if n == 2:
        return formatted[0] + " and " + formatted[1]
    result = ""
    i = 0
    while i < n - 1:
        if i > 0:
            result = result + ", "
        result = result + formatted[i]
        i = i + 1
    return result + ", and " + formatted[n - 1]


def format_role_model_label(model):
    variant = split_model_variant(model["id"])[1]
    name = model.get("name")
    if name:
        if len(variant) > 0:
            return name + " #" + variant
        return name
    return model["id"]


def format_role_summary(models):
    if len(models) == 0:
        return "none"
    parts = []
    for model in models:
        parts.append(format_role_model_label(model))
    return ", ".join(parts)


def toggle_role_model(models, candidate):
    candidate_base = split_model_variant(candidate["id"])[0].lower()
    candidate_id_lower = candidate["id"].lower()

    exact_index = -1
    i = 0
    while i < len(models):
        item_id_lower = models[i]["id"].lower()
        item_base_lower = split_model_variant(models[i]["id"])[0].lower()
        if item_id_lower == candidate_id_lower or item_base_lower == candidate_base:
            exact_index = i
            break
        i = i + 1

    if exact_index >= 0:
        result = []
        j = 0
        while j < len(models):
            if j != exact_index:
                result.append(models[j])
            j = j + 1
        return result

    candidate_name = candidate.get("name")
    candidate_name_lower = candidate_name.lower() if isinstance(candidate_name, str) else ""
    if len(candidate_name_lower) > 0 and "/" in candidate["id"]:
        placeholder_index = -1
        i = 0
        while i < len(models):
            item_id = models[i]["id"]
            if "/" not in item_id and item_id.lower() == candidate_name_lower:
                placeholder_index = i
                break
            i = i + 1
        if placeholder_index >= 0:
            result = []
            j = 0
            while j < len(models):
                if j == placeholder_index:
                    result.append(candidate)
                else:
                    result.append(models[j])
                j = j + 1
            return result

    result = []
    for model in models:
        result.append(model)
    result.append(candidate)
    return result


def set_role_model_variant(models, candidate, variant):
    updated = {"id": with_model_variant(candidate["id"], variant)}
    if candidate.get("name"):
        updated["name"] = candidate["name"]
    target_base_lower = split_model_variant(updated["id"])[0].lower()

    existing_index = -1
    i = 0
    while i < len(models):
        if split_model_variant(models[i]["id"])[0].lower() == target_base_lower:
            existing_index = i
            break
        i = i + 1

    if existing_index >= 0:
        result = []
        j = 0
        while j < len(models):
            if j == existing_index:
                result.append(updated)
            else:
                result.append(models[j])
            j = j + 1
        return result

    candidate_name = candidate.get("name")
    candidate_name_lower = candidate_name.lower() if isinstance(candidate_name, str) else ""
    if len(candidate_name_lower) > 0 and "/" in updated["id"]:
        placeholder_index = -1
        i = 0
        while i < len(models):
            item_id = models[i]["id"]
            if "/" not in item_id and item_id.lower() == candidate_name_lower:
                placeholder_index = i
                break
            i = i + 1
        if placeholder_index >= 0:
            result = []
            j = 0
            while j < len(models):
                if j == placeholder_index:
                    result.append(updated)
                else:
                    result.append(models[j])
                j = j + 1
            return result

    result = []
    for model in models:
        result.append(model)
    result.append(updated)
    return result


# ============================================================================
# Tier 1 invariants & Tier 2 triggers
# ============================================================================

def build_invariants(roles=None):
    if roles is None:
        roles = DEFAULT_ROLE_MODELS
    implementers = format_role_model_list(roles["implementer"])
    reviewers = format_role_model_list(roles["reviewer"])
    problem_solvers = format_role_model_list(roles["problemSolver"])

    if implementers:
        if len(roles["implementer"]) > 1:
            impl_clause = "parallel implementation & mutual review (" + implementers + ")"
        else:
            impl_clause = "swarming (" + implementers + ")"
    else:
        impl_clause = "swarming"

    if reviewers and problem_solvers:
        review_clause = "adversarial review (" + reviewers + " primarily; " + problem_solvers + " only in exceptional cases)"
    elif reviewers:
        review_clause = "adversarial review (" + reviewers + ")"
    elif problem_solvers:
        review_clause = "hardcore adversarial review (" + problem_solvers + " only in exceptional cases)"
    else:
        review_clause = "adversarial review"

    line1 = "- **Proportionality**: handle questions and small edits directly\u2014no planning preambles, extra turns, or subagents. Reserve plans, " + impl_clause + ", and " + review_clause + " for substantial, risky, or clearly parallel work; never delegate recursively from subagents."
    line2 = "- **Minimal & uncapped**: simplest clean design, tight diffs, delete dead code; no artificial limits or caps."
    line3 = "- **Verify & finish**: watch edge cases, perf, and correctness as you write; prove changes with real targeted tests/runs and fix failures before stopping."
    return "# Invariants\n\n" + line1 + "\n" + line2 + "\n" + line3


def build_default_triggers(roles=None):
    if roles is None:
        roles = DEFAULT_ROLE_MODELS
    implementers = format_role_model_list(roles["implementer"])
    reviewers = format_role_model_list(roles["reviewer"])
    problem_solvers = format_role_model_list(roles["problemSolver"])

    if implementers:
        if len(roles["implementer"]) > 1:
            impl_sentence = "Swarm implementation and cross-review each other with " + implementers + "."
        else:
            impl_sentence = "Swarm implementation with " + implementers + "."
    else:
        impl_sentence = "Swarm implementation."

    if reviewers and problem_solvers:
        allonsy_review = "Use " + reviewers + " as primary adversarial reviewer (" + problem_solvers + " only in exceptional cases)."
        jaccuse_lead = "Review adversarially with " + reviewers + " as primary reviewer (" + problem_solvers + " only in exceptional cases)."
    elif reviewers:
        allonsy_review = "Use " + reviewers + " as primary adversarial reviewer."
        jaccuse_lead = "Review adversarially with " + reviewers + "."
    elif problem_solvers:
        allonsy_review = "Escalate hardcore adversarial review to " + problem_solvers + " only in exceptional cases."
        jaccuse_lead = "Review adversarially (escalate to " + problem_solvers + " only in exceptional cases)."
    else:
        allonsy_review = "Review adversarially."
        jaccuse_lead = "Review adversarially."

    return {
        "allons-y!": impl_sentence + " " + allonsy_review + " Commit small and often. Push every milestone.",
        "nonpareil!": "No artificial limits or caps. Audit performance and correctness.",
        "veritas!": "Prove every change with real tests and execution. Verify edge cases; never assume.",
        "laconic!": "Keep it minimal. Simplest clean design, tight diff, remove dead code, no bloat.",
        "maquette!": "Design before editing. Outline the plan, tradeoffs, and invariants first.",
        "bravura!": "Finish end-to-end without stopping early. Resolve every failure and cleanup item until everything passes.",
        "j'accuse!": jaccuse_lead + " Try to break it\u2014hunt for bugs, race conditions, security flaws, and weak assumptions.",
    }


def resolve_triggers(overrides=None, all_trigger=None, base_triggers=None):
    if base_triggers is None:
        base_triggers = build_default_triggers(DEFAULT_ROLE_MODELS)
    if all_trigger is None:
        all_trigger = DEFAULT_ALL_TRIGGER

    merged = {}
    for key in base_triggers.keys():
        merged[key] = base_triggers[key]

    if isinstance(overrides, dict):
        for key in overrides.keys():
            value = overrides[key]
            if not isinstance(key, str) or key == "":
                continue
            if not isinstance(value, str):
                continue
            merged[key] = value

    all_key = all_trigger.lower() if isinstance(all_trigger, str) else ""
    parts = []
    for key in merged.keys():
        value = merged[key]
        if not isinstance(value, str):
            continue
        if all_key != "" and key.lower() == all_key:
            continue
        if len(value) > 0:
            parts.append(value)
    combined = " ".join(parts)

    if isinstance(all_trigger, str) and all_trigger != "":
        already_set = False
        for key in merged.keys():
            if key.lower() == all_key:
                already_set = True
                break
        if not already_set and len(combined) > 0:
            merged[all_trigger] = combined

    return merged


def expand_text(text, triggers):
    if not isinstance(text, str) or len(text) == 0:
        return text
    if not isinstance(triggers, dict):
        return text

    keys = []
    lookup = {}
    for key in triggers.keys():
        if not isinstance(key, str) or len(key) == 0:
            continue
        value = triggers[key]
        if not isinstance(value, str):
            continue
        low = key.lower()
        if low not in lookup:
            keys.append(key)
        lookup[low] = value

    if len(keys) == 0:
        return text

    # Stable insertion sort by trigger length descending (longest match first).
    i = 1
    while i < len(keys):
        j = i
        while j > 0 and len(keys[j]) > len(keys[j - 1]):
            tmp = keys[j]
            keys[j] = keys[j - 1]
            keys[j - 1] = tmp
            j = j - 1
        i = i + 1

    key_lows = []
    for key in keys:
        key_lows.append(key.lower())

    lower_text = text.lower()
    n = len(text)
    out = []
    pos = 0
    while pos < n:
        matched = -1
        mi = 0
        while mi < len(key_lows):
            kl = key_lows[mi]
            klen = len(kl)
            if pos + klen <= n and lower_text[pos:pos + klen] == kl:
                matched = mi
                break
            mi = mi + 1
        if matched >= 0:
            out.append(lookup[key_lows[matched]])
            pos = pos + len(key_lows[matched])
        else:
            out.append(text[pos])
            pos = pos + 1
    return "".join(out)


def active_invariants(cfg):
    if not cfg.get("invariants_enabled", True):
        return ""
    custom = cfg.get("invariants_custom", "")
    if isinstance(custom, str) and len(custom.strip()) > 0:
        return custom
    return build_invariants(cfg["roles"])


# ============================================================================
# Persistent configuration
# ============================================================================

def default_config():
    return {
        "roles": clone_role_models(DEFAULT_ROLE_MODELS),
        "invariants_enabled": True,
        "invariants_custom": "",
        "triggers": {},
    }


def load_config():
    cfg = default_config()
    raw = ""
    try:
        raw = abra.store.get("allonsy")
    except Exception:
        raw = ""
    if not isinstance(raw, str) or len(raw.strip()) == 0:
        return cfg
    try:
        data = json.loads(raw)
    except Exception:
        return cfg
    if not isinstance(data, dict):
        return cfg

    if "roles" in data:
        cfg["roles"] = normalize_role_models(data["roles"], DEFAULT_ROLE_MODELS)

    if "invariants_enabled" in data:
        cfg["invariants_enabled"] = bool(data["invariants_enabled"])
    elif "invariants" in data:
        inv_raw = data["invariants"]
        if inv_raw is False:
            cfg["invariants_enabled"] = False
        elif isinstance(inv_raw, str):
            if len(inv_raw.strip()) > 0:
                cfg["invariants_custom"] = inv_raw
            else:
                cfg["invariants_enabled"] = False

    if "invariants_custom" in data and isinstance(data["invariants_custom"], str):
        cfg["invariants_custom"] = data["invariants_custom"]

    trigs = data.get("triggers")
    if isinstance(trigs, dict):
        clean = {}
        for key in trigs.keys():
            value = trigs[key]
            if isinstance(key, str) and key != "" and isinstance(value, str):
                clean[key] = value
        cfg["triggers"] = clean

    return cfg


def save_config(cfg):
    try:
        abra.store.set("allonsy", json.dumps(cfg))
    except Exception:
        pass
    try:
        abra.rebuild_system_prompt()
    except Exception:
        pass


# ============================================================================
# Model catalog helpers
# ============================================================================

def catalog_models():
    raw = None
    try:
        raw = abra.models()
    except Exception:
        raw = None
    arr = raw
    if isinstance(raw, str):
        try:
            arr = json.loads(raw)
        except Exception:
            arr = []
    if not isinstance(arr, list):
        arr = []

    result = []
    seen = {}
    for entry in arr:
        mid = ""
        name = ""
        if isinstance(entry, str):
            mid = entry.strip()
        elif isinstance(entry, dict):
            rid = entry.get("id")
            mid = rid.strip() if isinstance(rid, str) else ""
            rname = entry.get("name")
            name = rname.strip() if isinstance(rname, str) else ""
        if len(mid) == 0:
            continue
        key = mid.lower()
        if key in seen:
            continue
        seen[key] = True
        model = {"id": mid}
        if len(name) > 0 and name != mid:
            model["name"] = name
        result.append(model)

    for role_key in ROLE_KEYS:
        for default_model in DEFAULT_ROLE_MODELS[role_key]:
            dkey = default_model["id"].lower()
            if dkey not in seen:
                seen[dkey] = True
                result.append({"id": default_model["id"]})

    return result


def available_candidates(selected):
    selected_bases = {}
    for model in selected:
        selected_bases[split_model_variant(model["id"])[0].lower()] = True
    result = []
    seen = {}
    for model in catalog_models():
        base = split_model_variant(model["id"])[0].lower()
        if base in selected_bases or base in seen:
            continue
        seen[base] = True
        result.append(model)
    return result


def all_variant_candidates(selected):
    result = []
    seen = {}
    for model in selected:
        base = split_model_variant(model["id"])[0].lower()
        if base in seen:
            continue
        seen[base] = True
        result.append(model)
    for model in catalog_models():
        base = split_model_variant(model["id"])[0].lower()
        if base in seen:
            continue
        seen[base] = True
        result.append(model)
    return result


def wrap_line(line, width):
    if width <= 0:
        width = 78
    if len(line) <= width:
        return [line]
    out = []
    cur = ""
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == " ":
            if len(cur) < width:
                cur = cur + " "
            else:
                out.append(cur)
                cur = ""
            i = i + 1
        else:
            j = i
            while j < n and line[j] != " ":
                j = j + 1
            word = line[i:j]
            if len(cur) + len(word) <= width:
                cur = cur + word
            else:
                if len(cur) > 0:
                    out.append(cur)
                    cur = ""
                while len(word) > width:
                    out.append(word[:width])
                    word = word[width:]
                cur = word
            i = j
    if len(cur) > 0 or len(out) == 0:
        out.append(cur)
    return out


def preview_lines(cfg):
    roles = cfg["roles"]
    triggers = resolve_triggers(cfg["triggers"], DEFAULT_ALL_TRIGGER, build_default_triggers(roles))
    raw_lines = []
    raw_lines.append("Core roles:")
    raw_lines.append("\u2022 Implementer: " + format_role_summary(roles["implementer"]))
    raw_lines.append("\u2022 Reviewer: " + format_role_summary(roles["reviewer"]))
    raw_lines.append("\u2022 Problem-Solver: " + format_role_summary(roles["problemSolver"]))
    raw_lines.append("")
    raw_lines.append("Tier 1 invariants:")

    if cfg["invariants_enabled"]:
        custom = cfg["invariants_custom"]
        if isinstance(custom, str) and len(custom.strip()) > 0:
            inv_text = custom
        else:
            inv_text = build_invariants(roles)
    else:
        inv_text = "(disabled)"

    if len(inv_text) == 0:
        raw_lines.append("(empty)")
    else:
        for part in inv_text.split("\n"):
            raw_lines.append(part)

    raw_lines.append("")
    raw_lines.append("Tier 2 triggers:")
    for key in triggers.keys():
        raw_lines.append(key + ":")
        value = triggers[key]
        if isinstance(value, str) and len(value) > 0:
            for part in value.split("\n"):
                raw_lines.append(part)
        else:
            raw_lines.append("(unset)")

    wrapped = []
    for line in raw_lines:
        for part in wrap_line(line, 78):
            wrapped.append(part)
    return wrapped


def show_preview(cfg):
    lines = preview_lines(cfg)
    opts = []
    for line in lines:
        label = line if len(line) > 0 else " "
        opts.append({"label": label, "desc": ""})
    if len(opts) == 0:
        opts.append({"label": " ", "desc": ""})
    abra.ui.select("Allonsy \u2014 Active Prompts (Esc/Enter to close)", opts)


# ============================================================================
# Interactive role menu handlers
# ============================================================================

def notify(level, msg):
    try:
        abra.ui.notify(level, msg)
    except Exception:
        pass


def flow_set_variant(role, cfg):
    meta = ROLE_META[role]
    candidates = all_variant_candidates(cfg["roles"][role])
    if len(candidates) == 0:
        notify("info", "No models available to set a variant on.")
        return
    opts = []
    for model in candidates:
        opts.append({
            "label": format_role_model_label(model),
            "desc": model["id"],
        })
    idx = abra.ui.select("Variant for " + meta["label"] + " model", opts)
    if idx < 0 or idx >= len(candidates):
        return
    model = candidates[idx]
    base_id = split_model_variant(model["id"])[0]
    current_variant = split_model_variant(model["id"])[1]
    label = model.get("name") if model.get("name") else base_id
    title = "Variant for " + label
    if len(current_variant) > 0:
        title = title + " (current #" + current_variant + ")"
    entered = abra.ui.input(
        title,
        "e.g. low, medium, high, xhigh, max (empty = default)",
        0,
    )
    if entered is None:
        return
    v = entered.strip()
    while len(v) > 0 and v[0] == "#":
        v = v[1:].strip()
    updated_list = set_role_model_variant(cfg["roles"][role], model, v)
    cfg["roles"][role] = updated_list
    save_config(cfg)
    suffix = " #" + v if len(v) > 0 else " (default)"
    notify("ok", meta["label"] + ": " + label + suffix)


def flow_add_custom(role, cfg):
    meta = ROLE_META[role]
    raw = abra.ui.input(
        "Add custom " + meta["label"] + " model",
        "providerID/modelID, providerID/modelID#variant, or a model name",
        0,
    )
    if raw is None:
        return
    trimmed = raw.strip()
    if len(trimmed) == 0:
        return
    base_id = split_model_variant(trimmed)[0].lower()
    matched = None
    for model in catalog_models():
        if model["id"].lower() == base_id or model["id"].lower() == trimmed.lower():
            matched = model
            break
    if matched is not None and matched.get("name"):
        normalized = normalize_role_model({"id": trimmed, "name": matched.get("name")})
    else:
        normalized = normalize_role_model(trimmed)
    if normalized is None:
        return
    already = False
    for existing in cfg["roles"][role]:
        if existing["id"].lower() == normalized["id"].lower():
            already = True
            break
    if already:
        notify("info", normalized["id"] + " is already assigned to " + meta["label"] + ".")
        return
    cfg["roles"][role] = cfg["roles"][role] + [normalized]
    save_config(cfg)
    label = normalized.get("name") if normalized.get("name") else normalized["id"]
    notify("ok", "Added " + label + " to " + meta["label"] + ".")


def edit_role(role, cfg):
    meta = ROLE_META[role]
    while True:
        selected = cfg["roles"][role]
        entries = []

        for model in selected:
            variant = split_model_variant(model["id"])[1]
            display = model.get("name") if model.get("name") else model["id"]
            desc = model["id"]
            if len(variant) > 0:
                desc = desc + " (variant #" + variant + ")"
            entries.append({
                "kind": "toggle",
                "model": model,
                "opt": {
                    "label": "[x] " + display,
                    "desc": desc,
                },
            })

        count = len(selected)
        noun = "model" if count == 1 else "models"
        entries.append({
            "kind": "done",
            "opt": {
                "label": "Done \u2014 Back to roles",
                "desc": "Keep " + str(count) + " " + noun + " for " + meta["label"],
            },
        })
        entries.append({
            "kind": "variant",
            "opt": {
                "label": "Set variant...",
                "desc": "Assign #high, #xhigh, #max, etc. to a model",
            },
        })
        entries.append({
            "kind": "custom",
            "opt": {
                "label": "+ Add custom model...",
                "desc": "Enter providerID/modelID, providerID/modelID#variant, or a model name",
            },
        })
        entries.append({
            "kind": "clear",
            "opt": {
                "label": "Clear role",
                "desc": "Remove all models from " + meta["label"],
            },
        })

        for model in available_candidates(selected):
            display = model.get("name") if model.get("name") else model["id"]
            entries.append({
                "kind": "toggle",
                "model": model,
                "opt": {
                    "label": "[ ] " + display,
                    "desc": model["id"],
                },
            })

        opts = []
        for entry in entries:
            opts.append(entry["opt"])

        choice = abra.ui.select(
            meta["label"] + " Models (" + str(count) + " selected)",
            opts,
        )
        if choice < 0:
            return
        if choice >= len(entries):
            continue

        entry = entries[choice]
        kind = entry["kind"]
        if kind == "done":
            return
        elif kind == "toggle":
            cfg["roles"][role] = toggle_role_model(cfg["roles"][role], entry["model"])
            save_config(cfg)
        elif kind == "variant":
            flow_set_variant(role, cfg)
        elif kind == "custom":
            flow_add_custom(role, cfg)
        elif kind == "clear":
            if abra.ui.confirm("Clear " + meta["label"] + " models?", False):
                cfg["roles"][role] = []
                save_config(cfg)
                notify("info", "Cleared " + meta["label"] + " models.")


def open_menu():
    cfg = load_config()
    while True:
        roles = cfg["roles"]
        opts = []
        for role in ROLE_KEYS:
            meta = ROLE_META[role]
            assigned = roles[role]
            opts.append({
                "label": meta["label"] + " (" + str(len(assigned)) + ")",
                "desc": meta["summary"] + " \u2014 " + format_role_summary(assigned),
            })

        opts.append({
            "label": "Preview generated prompts",
            "desc": "Inspect active Tier 1 invariants and Tier 2 trigger expansions",
        })

        inv_state = "on" if cfg["invariants_enabled"] else "off"
        custom_inv = cfg.get("invariants_custom", "")
        inv_kind = "custom text" if isinstance(custom_inv, str) and len(custom_inv.strip()) > 0 else "dynamic from roles"
        opts.append({
            "label": "Tier 1 invariants: " + inv_state,
            "desc": inv_kind + " \u2014 select to toggle on/off",
        })

        opts.append({
            "label": "Reset to defaults",
            "desc": "Restore baseline Implementer, Reviewer, and Problem-Solver models",
        })
        opts.append({
            "label": "Exit",
            "desc": "Close Allonsy menu",
        })

        choice = abra.ui.select("Allonsy \u2014 Core Role Models", opts)
        if choice < 0:
            return

        if choice < len(ROLE_KEYS):
            edit_role(ROLE_KEYS[choice], cfg)
        elif choice == len(ROLE_KEYS):
            show_preview(cfg)
        elif choice == len(ROLE_KEYS) + 1:
            cfg["invariants_enabled"] = not cfg["invariants_enabled"]
            save_config(cfg)
            if cfg["invariants_enabled"]:
                notify("info", "Tier 1 invariants enabled.")
            else:
                notify("info", "Tier 1 invariants disabled.")
        elif choice == len(ROLE_KEYS) + 2:
            if abra.ui.confirm("Reset role models?", False):
                cfg = default_config()
                save_config(cfg)
                notify("ok", "Role models reset to defaults.")
        else:
            return


# ============================================================================
# Plugin Hooks
# ============================================================================

def on_system_prompt(ctx=None):
    cfg = load_config()
    return active_invariants(cfg)


def on_user_prompt(text, ctx=None):
    cfg = load_config()
    triggers = resolve_triggers(
        cfg["triggers"],
        DEFAULT_ALL_TRIGGER,
        build_default_triggers(cfg["roles"]),
    )
    return expand_text(text, triggers)


def on_command(cmd, args, ctx=None):
    if cmd == "/allonsy" or cmd == "/roles":
        open_menu()
        return None
    return None
