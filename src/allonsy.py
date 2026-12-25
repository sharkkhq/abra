# Core delegation settings and prompt expansion in Abra's embedded Chai VM.

import json
import tomllib

ROLE_KEYS = ["implementer", "reviewer", "problemSolver"]

ROLE_LABELS = {
    "implementer": "Implementer",
    "reviewer": "Reviewer",
    "problemSolver": "Problem-Solver",
}

GIT_GUIDANCE = "In Git repositories, make small, frequent commits."
DEFAULT_ALL_TRIGGER = "carte blanche!"


# ============================================================================
# Role model normalization & formatting
# ============================================================================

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
        model_id = item.get("id") if isinstance(item, dict) else item
        if not isinstance(model_id, str) or not model_id.strip():
            continue
        raw = _abra_resolve_role(model_id.strip())
        if not raw:
            continue
        model = json.loads(raw)
        key = model["base"]
        if key in seen:
            continue
        seen[key] = True
        result.append(model)
    return result


def read_role_field(record, key):
    if key in record:
        return record[key]
    if key == "problemSolver":
        if "problem_solver" in record:
            return record["problem_solver"]
        if "problem-solver" in record:
            return record["problem-solver"]
    return None


def normalize_role_models(inp):
    result = {}
    for key in ROLE_KEYS:
        value = read_role_field(inp, key) if isinstance(inp, dict) else None
        result[key] = normalize_role_model_list(value)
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


def format_role_summary(models):
    if len(models) == 0:
        return "none"
    parts = []
    for model in models:
        parts.append(model["name"])
    return ", ".join(parts)


# ============================================================================
# Role guidance and shortcuts
# ============================================================================

def role_guidance(roles, review_only=False):
    parts = []
    implementers = format_role_model_list(roles["implementer"])
    reviewers = format_role_model_list(roles["reviewer"])
    problem_solvers = format_role_model_list(roles["problemSolver"])
    if implementers and not review_only:
        if len(roles["implementer"]) > 1:
            parts.append("Use " + implementers + " for parallel implementation and cross-review.")
        else:
            parts.append("Use " + implementers + " for implementation.")
    if reviewers:
        parts.append("Use " + reviewers + " for adversarial review.")
    if problem_solvers:
        parts.append("Reserve " + problem_solvers + " for exceptional problems.")
    return " ".join(parts)


def role_triggers(cfg):
    # Old saved trigger overrides remain usable. Never expand an empty role
    # assignment into an instruction to delegate to unspecified models.
    merged = {}
    team = role_guidance(cfg["roles"])
    review = role_guidance(cfg["roles"], True)
    if team:
        merged["allons-y!"] = team
        merged[DEFAULT_ALL_TRIGGER] = team
    if review:
        merged["j'accuse!"] = review
    for key in cfg["triggers"].keys():
        merged[key.lower()] = cfg["triggers"][key]
    return merged


def expand_text(text, triggers):
    if not isinstance(text, str) or len(text) == 0:
        return text
    if not triggers:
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


def active_guidance(cfg):
    # Keep the existing preference keys so installed profiles retain their settings.
    if not cfg.get("invariants_enabled", True):
        return ""
    custom = cfg.get("invariants_custom", "")
    if isinstance(custom, str) and len(custom.strip()) > 0:
        return custom
    guidance = role_guidance(cfg["roles"])
    return "When delegating: " + guidance if guidance else ""


# ============================================================================
# Persistent configuration
# ============================================================================

def default_config():
    return {
        "roles": normalize_role_models(None),
        "git_guidance": GIT_GUIDANCE,
        "invariants_enabled": True,
        "invariants_custom": "",
        "triggers": {},
    }


_config_error = ""


def load_config():
    global _config_error
    cfg = default_config()
    raw = _abra_allonsy_get()
    try:
        if raw is None:
            legacy = _abra_allonsy_get(True)
            if not legacy:
                return cfg
            data = json.loads(legacy)
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
        else:
            data = tomllib.loads(raw)
            validate_settings(data)
    except ValueError as err:
        name = "legacy Allonsy settings" if raw is None else "~/.abra/allonsy.toml"
        message = name + ": " + str(err)
        if message != _config_error:
            abra.ui.notify("error", message)
            _config_error = message
        return None

    _config_error = ""
    if isinstance(data.get("git_guidance"), str):
        cfg["git_guidance"] = data["git_guidance"]

    if "roles" in data:
        cfg["roles"] = normalize_role_models(data["roles"])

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
                clean[key.lower()] = value
        cfg["triggers"] = clean

    return cfg


def validate_settings(data):
    for key in data:
        value = data[key]
        if key in ("git_guidance", "invariants_custom") and isinstance(value, str):
            continue
        if key == "invariants_enabled" and isinstance(value, bool):
            continue
        if key == "roles" and isinstance(value, dict):
            for role in value:
                if role not in ("implementer", "reviewer", "problem_solver") or not isinstance(value[role], list):
                    raise ValueError("invalid role: " + role)
                for model in value[role]:
                    if not isinstance(model, str) or not model.strip():
                        raise ValueError("expected model IDs in roles." + role)
            continue
        if key == "triggers" and isinstance(value, dict):
            for trigger in value:
                if not trigger or not isinstance(value[trigger], str):
                    raise ValueError("invalid shortcut: " + trigger)
            continue
        raise ValueError("unknown or invalid setting: " + key)


def toml_string(value):
    # JSON string escapes are valid in TOML basic strings except raw DEL.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def config_toml(cfg):
    lines = [
        "git_guidance = " + toml_string(cfg["git_guidance"]),
        "invariants_enabled = " + ("true" if cfg["invariants_enabled"] else "false"),
        "invariants_custom = " + toml_string(cfg["invariants_custom"]),
        "", "[roles]",
    ]
    for role in ROLE_KEYS:
        key = "problem_solver" if role == "problemSolver" else role
        ids = [toml_string(model["id"]) for model in cfg["roles"][role]]
        lines.append(key + " = [" + ", ".join(ids) + "]")
    lines.extend(["", "[triggers]"])
    for key in cfg["triggers"]:
        lines.append(toml_string(key) + " = " + toml_string(cfg["triggers"][key]))
    return "\n".join(lines) + "\n"


def save_config(cfg):
    if not _abra_allonsy_set(config_toml(cfg)):
        raise RuntimeError("Could not save Allonsy settings")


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
    triggers = role_triggers(cfg)
    raw_lines = []
    raw_lines.append("Core roles:")
    raw_lines.append("\u2022 Implementer: " + format_role_summary(roles["implementer"]))
    raw_lines.append("\u2022 Reviewer: " + format_role_summary(roles["reviewer"]))
    raw_lines.append("\u2022 Problem-Solver: " + format_role_summary(roles["problemSolver"]))
    raw_lines.append("")
    raw_lines.append("Always-on guidance:")
    raw_lines.append(cfg["git_guidance"] or "(disabled)")
    raw_lines.append("")
    raw_lines.append("Model guidance:")

    inv_text = active_guidance(cfg) if cfg["invariants_enabled"] else "(disabled)"

    if len(inv_text) == 0:
        raw_lines.append("(empty)")
    else:
        for part in inv_text.split("\n"):
            raw_lines.append(part)

    raw_lines.append("")
    raw_lines.append("Role shortcuts:")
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

def choose_model(role, cfg, index):
    selected = cfg["roles"][role]
    current = selected[index]["id"] if index >= 0 else ""
    model = abra.ui.pick_model(ROLE_LABELS[role] + " model", current)
    if not model:
        return
    for i in range(len(selected)):
        if selected[i]["base"] == model["base"]:
            if index >= 0 and index != i:
                abra.ui.notify("info", "Already assigned to this role.")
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
            opts.append({"label": model["name"], "desc": model.get("provider", "")})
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
            action = abra.ui.select(selected[index]["name"], ["Change model or effort", "Remove from role"])
            if action == 0:
                choose_model(role, cfg, index)
            elif action == 1:
                cfg["roles"][role] = selected[:index] + selected[index + 1:]
                save_config(cfg)
        elif abra.ui.confirm("Clear " + label + " models?", False):
            cfg["roles"][role] = []
            save_config(cfg)


def edit_prompts(cfg):
    while True:
        triggers = role_triggers(cfg)
        keys = ["allons-y!", DEFAULT_ALL_TRIGGER, "j'accuse!"]
        for key in triggers:
            if key not in keys:
                keys.append(key)
        opts = ["Git guidance", "Delegation guidance"]
        for key in keys:
            kind = "custom" if key in cfg["triggers"] else "from roles"
            opts.append({"label": key, "desc": kind})
        opts.append("+ Add shortcut")
        choice = abra.ui.select("Edit prompts", opts)
        if choice < 0:
            return
        if choice < 2:
            field = "git_guidance" if choice == 0 else "invariants_custom"
            hint = "Empty disables Git guidance" if choice == 0 else "Empty restores role guidance"
            value = abra.ui.input(opts[choice], hint, False, cfg[field])
            if value is None:
                continue
            cfg[field] = value.strip()
        else:
            if choice == len(opts) - 1:
                key = abra.ui.input("New shortcut", "Trigger phrase")
                if not key or not key.strip():
                    continue
                key = key.strip().lower()
            else:
                key = keys[choice - 2]
            current = triggers.get(key, "")
            value = abra.ui.input("Prompt: " + key, "Empty removes override", False, current)
            if value is None or value == current:
                continue
            if value.strip():
                cfg["triggers"][key] = value.strip()
            elif key in cfg["triggers"]:
                del cfg["triggers"][key]
        save_config(cfg)


def save_host_allonsy():
    raw = _abra_allonsy_get()
    data = tomllib.loads(raw)
    validate_settings(data)
    for ids in data.get("roles", {}).values():
        if len(normalize_role_model_list(ids)) != len(ids):
            return False
    return _abra_allonsy_set(raw)


def open_allonsy(remote=False):
    global _config_error
    _config_error = ""
    cfg = load_config()
    if cfg is None:
        return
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
            "desc": "Model guidance and shortcuts",
        })

        inv_state = "on" if cfg["invariants_enabled"] else "off"
        custom_inv = cfg.get("invariants_custom", "")
        inv_kind = "custom text" if isinstance(custom_inv, str) and len(custom_inv.strip()) > 0 else "from assigned roles"
        opts.append({
            "group": "Prompts",
            "label": "Model guidance: " + inv_state,
            "desc": inv_kind,
        })

        opts.append({"group": "Prompts", "label": "Edit prompts", "desc": "Guidance and shortcuts"})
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

        choice = abra.ui.select("Allonsy (remote host)" if remote else "Allonsy", opts)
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
                abra.ui.notify("info", "Model guidance enabled.")
            else:
                abra.ui.notify("info", "Model guidance disabled.")
        elif choice == len(ROLE_KEYS) + 2:
            edit_prompts(cfg)
        elif choice == len(ROLE_KEYS) + 3:
            if abra.ui.confirm("Reset all Allonsy settings?", False):
                cfg = default_config()
                save_config(cfg)
                abra.ui.notify("ok", "Allonsy settings reset to defaults.")
        else:
            return


# ============================================================================
# Prompt construction
# ============================================================================

def allonsy_guidance():
    cfg = load_config()
    if cfg is None:
        return ""
    return (cfg["git_guidance"] + "\n" + active_guidance(cfg)).strip()


def allonsy_expand(text):
    cfg = load_config()
    if cfg is None:
        return text
    return expand_text(text, role_triggers(cfg))
