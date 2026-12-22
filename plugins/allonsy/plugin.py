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

ROLE_LABELS = {
    "implementer": "Implementer",
    "reviewer": "Reviewer",
    "problemSolver": "Problem-Solver",
}

DEFAULT_ALL_TRIGGER = "carte blanche!"
COMMANDS = ["/allonsy"]


# ============================================================================
# Role model normalization & formatting
# ============================================================================

def clone_role_models(roles):
    result = {}
    for key in ROLE_KEYS:
        result[key] = normalize_role_model_list(roles[key])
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
    model = {"id": model_id}
    if len(name) > 0 and name != model_id:
        model["name"] = name
    for key in ["provider", "base"]:
        value = inp.get(key)
        if isinstance(value, str) and value:
            model[key] = value
    return model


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
            result[key] = normalize_role_model_list(fallback[key])
    return result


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
        if len(variant) > 0 and " · " not in name:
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

    n = len(text)
    out = []
    pos = 0
    while pos < n:
        matched = -1
        mi = 0
        while mi < len(key_lows):
            kl = key_lows[mi]
            klen = len(kl)
            if pos + klen <= n and text[pos:pos + klen].lower() == kl:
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
    if not abra.store.set("allonsy", json.dumps(cfg)):
        raise RuntimeError("Could not save Allonsy settings")
    abra.rebuild_system_prompt()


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


def choose_model(role, cfg, index):
    selected = cfg["roles"][role]
    current = selected[index]["id"] if index >= 0 else ""
    picked = abra.ui.pick_model(ROLE_LABELS[role] + " model", current)
    if not picked:
        return
    model = normalize_role_model(picked)
    if model is None:
        return

    # Resolve name-only defaults in place, and keep one effort per model.
    base = picked["base"].lower()
    label = picked["name"].split(" · ")[0].lower()
    for i in range(len(selected)):
        old = selected[i]
        old_id = old["id"].lower()
        old_base = old.get("base", split_model_variant(old_id)[0]).lower()
        if old_base == base or old_id == model["id"].lower() or ("/" not in old_id and old_id == label):
            if index >= 0 and index != i:
                notify("info", "Already assigned to this role.")
                return
            index = i
            break
    if index < 0:
        selected.append(model)
    else:
        selected[index] = model
    save_config(cfg)


def edit_role(role, cfg):
    label = ROLE_LABELS[role]
    while True:
        selected = cfg["roles"][role]
        opts = [{"label": "+ Add model", "desc": "Choose a provider and model"}]
        for model in selected:
            opts.append({"label": format_role_model_label(model), "desc": model.get("provider", "")})
        if selected:
            opts.append("Clear role")
        opts.append("Back to roles")
        choice = abra.ui.select(label + " models", opts)
        if choice < 0 or choice == len(opts) - 1:
            return
        if choice == 0:
            choose_model(role, cfg, -1)
        elif choice <= len(selected):
            index = choice - 1
            action = abra.ui.select(format_role_model_label(selected[index]), ["Change model or effort", "Remove from role"])
            if action == 0:
                choose_model(role, cfg, index)
            elif action == 1:
                cfg["roles"][role] = selected[:index] + selected[index + 1:]
                save_config(cfg)
        elif abra.ui.confirm("Clear " + label + " models?", False):
            cfg["roles"][role] = []
            save_config(cfg)


def open_menu():
    cfg = load_config()
    while True:
        roles = cfg["roles"]
        opts = []
        for role in ROLE_KEYS:
            assigned = roles[role]
            opts.append({
                "group": "Roles",
                "label": ROLE_LABELS[role] + " (" + str(len(assigned)) + ")",
                "desc": format_role_summary(assigned),
            })

        opts.append({
            "group": "Prompts",
            "label": "Preview prompts",
            "desc": "Invariants and triggers",
        })

        inv_state = "on" if cfg["invariants_enabled"] else "off"
        custom_inv = cfg.get("invariants_custom", "")
        inv_kind = "custom text" if isinstance(custom_inv, str) and len(custom_inv.strip()) > 0 else "dynamic from roles"
        opts.append({
            "group": "Prompts",
            "label": "Invariants: " + inv_state,
            "desc": inv_kind,
        })

        opts.append({
            "group": "Settings",
            "label": "Reset to defaults",
            "desc": "Reset all Allonsy settings",
        })
        opts.append({
            "group": "Settings",
            "label": "Exit",
            "desc": "Close Allonsy menu",
        })

        choice = abra.ui.select("Allonsy", opts)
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
            if abra.ui.confirm("Reset all Allonsy settings?", False):
                cfg = default_config()
                save_config(cfg)
                notify("ok", "Allonsy settings reset to defaults.")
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
    if cmd == "/allonsy":
        open_menu()
