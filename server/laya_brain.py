"""FF7FS Local Laya Tactical Brain Service (CPU-only, 0% GPU).

Loads the local `convaiinnovations/laya-multilingual` checkpoint (`E:\\GAP\\laya\\multilingual`)
on CPU and exposes a lightweight HTTP JSON endpoint (`POST http://127.0.0.1:18099/decide`)
used by `ff7fs_server.py` (`/mp/ai/decide`) to drive the PC AI Companion in BOTH:
  - Ally mode  (same team as Quest: follow, attack, heal_ally, hold, retreat)
  - Enemy mode (opposite team rival: hunt, attack, flank, retreat, hold)

Zero API cost, 100% offline, Portuguese-native, calibrated System-1 decisions (~200 ms on CPU).
"""
import argparse
import gc
import http.server
import json
import os
import socketserver
import threading
import time

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_MODEL_DIR = os.path.join(PROJECT_ROOT, "models", "laya-multilingual")

ALLY_QUESTIONS = {
    "tactic": {
        "type": "choice",
        "instructions": (
            "Choose the single best immediate tactical action for an AI battle-royale teammate. "
            "If the human teammate sent a recent chat order in Portuguese or English, prioritize honoring that order."
        ),
        "criteria": {
            "follow": "move toward and stay close to the human teammate (e.g. 'segue', 'vem', 'comigo', teammate is far away and no urgent danger)",
            "attack": "engage, aim at, and attack the nearest enemy (e.g. 'ataca', 'foca', 'mata', enemy is nearby in combat range)",
            "heal_ally": "rush to an injured or downed teammate to heal/revive/cover them (e.g. 'cura', 'socorro', 'ajuda', ally_hp is low)",
            "hold": "stop moving and hold the current defensive position (e.g. 'para', 'espera', 'fica ai', 'aguarda')",
            "retreat": "disengage and retreat to safety when own HP is very low or outside the safe zone (e.g. 'recua', 'foge', 'corre')",
        },
    }
}

ENEMY_COMBAT_QUESTIONS = {
    "tactic": {
        "type": "choice",
        "instructions": (
            "An enemy is currently in direct line of sight in a Battle Royale match. "
            "Weigh HP, enemy HP, distance, weapon/ammo, healing potions, safe zone pressure, and endgame alive count "
            "to choose the single best immediate combat tactic."
        ),
        "criteria": {
            "attack": "aggressive close-quarters assault (<16m) with rapid fire and melee combos when armed and healthy enough to win the duel, or final 1v1 showdown",
            "flank": "medium-range (14m-36m) lateral circle-strafe and aggressive push while firing to break enemy aim",
            "sniper": "long-distance (>32m) crouched scoped precision fire when armed with a gun and safe",
            "cover": "break line of sight behind cover to reload an empty weapon or drink a healing potion while wounded",
            "retreat": "disengage and escape immediately when critically wounded (<28% HP without potion) or unarmed against a ranged gunner",
        },
    },
    "resource": {
        "type": "choice",
        "instructions": "Choose whether to spend healing, cast offensive Materia, or conserve resources right now.",
        "criteria": {
            "heal_now": "wounded (<58% HP) and holding a healing potion or Cure Materia; prioritize healing immediately",
            "cast_materia": "enemy is in mid/close range (6m-32m) and healthy enough to cast offensive Fire/Thunder/Bio Materia",
            "conserve": "healthy (>65% HP) or out of potions; focus on gunplay/movement and conserve consumables",
        },
    },
}

ENEMY_STRAT_QUESTIONS = {
    "tactic": {
        "type": "choice",
        "instructions": (
            "No enemy is in direct line of sight right now in a Battle Royale match. "
            "Weigh safe zone distance/timer, Supply Drops, nearby chests/loot, healing needs, last-seen enemy intel, "
            "and remaining players to choose the single best strategic action."
        ),
        "criteria": {
            "rotate_zone": "move immediately into the next safe zone when outside it and the hazard zone is shrinking or about to shrink",
            "loot": "pursue nearby Supply Drops, chests, treasure boxes, or supplies when safe inside the zone or needing gear/potions",
            "ambush": "hold cover and set up a surprise ambush near a high-value objective or last-seen rival in late game",
            "hunt": "sprint to intercept the last known location of a rival spotted moments ago when well-geared and healthy",
        },
    },
    "resource": {
        "type": "choice",
        "instructions": "Choose whether to heal right now before the next fight or conserve items.",
        "criteria": {
            "heal_now": "wounded (<75% HP) while out of direct sight and holding a healing potion or Cure Materia",
            "conserve": "healthy (>=75% HP) or no healing item available; keep moving and looting",
        },
    },
}

HELI_JUMP_QUESTIONS = {
    "jump": {
        "type": "choice",
        "instructions": (
            "The player is flying in the Battle Royale transport helicopter toward their marked landing zone. "
            "Decide whether to jump out NOW or keep flying closer to the drop marker."
        ),
        "criteria": {
            "jump_now": "helicopter is close to the marked landing zone (<=110m), already passing the closest point to the marker, or flight timer is nearly over (<=4.5s remaining); eject and skydive now",
            "stay_fly": "helicopter is still far from the marked landing zone (>115m) and actively flying closer with plenty of flight time left; stay aboard and keep approaching",
        },
    }
}

INTERVENE_QUESTIONS = {
    "action": {
        "type": "choice",
        "instructions": (
            "Emergency Battle Royale intervention: the player character has been stuck >10s, looping in circles >10s, "
            "or taking heavy sudden damage. Choose the single best immediate recovery action."
        ),
        "criteria": {
            "relocate_escape": "abandon the blocked/looped spot or dead-end immediately and sprint to a new open strategic sector far away",
            "take_cover_heal": "break line of sight behind cover immediately to drink a healing potion or cast Cure Materia before re-engaging",
            "evasive_retreat": "disengage and sprint away from heavy enemy fire toward safer ground or the safe zone",
            "counter_attack": "enemy is very close and vulnerable right in front; turn and aggressively counter-attack immediately",
            "rotate_zone": "hazard zone is outside/closing; abandon current spot and sprint directly into the next safe zone",
        },
    }
}

ALLY_REPLIES_PT = {
    "follow": "Te seguindo!",
    "attack": "Atacando o inimigo!",
    "heal_ally": "Indo te ajudar e cobrir!",
    "hold": "Beleza, segurando posição aqui!",
    "retreat": "Recuando pra cobertura!",
}

_agent = None
_agent_lock = threading.Lock()
_state_lock = threading.Lock()
_model_dir = ""
_loading = False
_load_failed = False
_enabled = False


def load_laya(model_dir: str):
    """Load local neural weights on demand; falls back cleanly to fast heuristic mode if absent."""
    global _agent, _loading, _load_failed
    if not model_dir or not os.path.isdir(model_dir):
        print(
            f"[LayaBrain] Optional neural model not installed at {model_dir} — "
            "running lightweight heuristic tactical engine (run Setup Laya.bat to enable neural mode).",
            flush=True,
        )
        with _state_lock:
            _loading = False
        return
    t0 = time.time()
    try:
        print(f"[LayaBrain] Loading {model_dir} on CPU (0% GPU)...", flush=True)
        import laya
        loaded = laya.load(model_dir, device="cpu")
        with _state_lock:
            still_enabled = _enabled
            _loading = False
        if still_enabled:
            with _agent_lock:
                _agent = loaded
            print(f"[LayaBrain] Neural engine ready in {time.time() - t0:.2f}s!", flush=True)
        else:
            del loaded
            gc.collect()
            print("[LayaBrain] Laya was switched OFF during load; staying in standby.", flush=True)
    except Exception as exc:
        print(f"[LayaBrain] Neural engine unavailable ({exc}); falling back to heuristic engine.", flush=True)
        with _state_lock:
            _loading = False
            _load_failed = True
        with _agent_lock:
            _agent = None


def ensure_loaded_async() -> str:
    """Start loading the neural model in a background thread only when Laya is enabled."""
    global _loading, _enabled
    with _state_lock:
        _enabled = True
        if _agent is not None:
            return "loaded"
        if _loading:
            return "loading"
        if _load_failed or not _model_dir or not os.path.isdir(_model_dir):
            return "heuristic"
        _loading = True
    threading.Thread(target=load_laya, args=(_model_dir,), daemon=True).start()
    return "loading"


def unload_laya() -> str:
    """Release neural model memory back to the OS when Laya is switched OFF."""
    global _agent, _enabled
    with _state_lock:
        _enabled = False
    was_loaded = False
    with _agent_lock:
        if _agent is not None:
            _agent = None
            was_loaded = True
    if was_loaded:
        gc.collect()
        print("[LayaBrain] Unloaded neural model (Laya OFF -> low-RAM standby).", flush=True)
    return "standby"


def _heuristic_decide(role: str, payload: dict, hp: float, ally_hp: float, ally_dist: float, enemy_dist: float, chat: str) -> dict:
    """Fast zero-dependency tactical fallback when optional neural weights are not installed."""
    t0 = time.time()
    c_low = chat.lower()
    if role == "ally":
        if any(w in c_low for w in ("cura", "socorro", "ajuda", "heal", "revive")) or ally_hp < 45.0:
            tactic = "heal_ally"
        elif any(w in c_low for w in ("para", "espera", "fica", "hold", "wait")):
            tactic = "hold"
        elif any(w in c_low for w in ("recua", "foge", "corre", "retreat")) or hp < 30.0:
            tactic = "retreat"
        elif any(w in c_low for w in ("ataca", "foca", "mata", "attack")) or enemy_dist < 28.0:
            tactic = "attack"
        else:
            tactic = "follow"
    else:
        in_los = bool(payload.get("enemy_los", False))
        outside_zone = bool(payload.get("outside_zone", False))
        has_box = bool(payload.get("box_near", False)) or float(payload.get("box_dist_m", 999.0)) < 120.0
        has_supply = bool(payload.get("supply_near", False))
        if in_los:
            if hp < 28.0:
                tactic = "retreat"
            elif enemy_dist < 11.0:
                tactic = "attack"
            elif enemy_dist > 28.0:
                tactic = "snipe"
            else:
                tactic = "flank"
        else:
            if outside_zone:
                tactic = "rotate_zone"
            elif has_supply or has_box:
                tactic = "loot"
            else:
                tactic = "hunt"
    return {
        "ok": True,
        "engine": "laya-heuristic",
        "role": role,
        "tactic": tactic,
        "confidence": 0.92,
        "probabilities": {tactic: 0.92},
        "reply_pt": ALLY_REPLIES_PT.get(tactic, "") if role == "ally" else "",
        "latency_ms": round((time.time() - t0) * 1000.0, 2),
    }


def _decide_marker(payload: dict) -> dict:
    """Strategic map-marker selection owned strictly by Laya neural (`laya-multilingual`)."""
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return {"ok": True, "engine": "none", "mode": "marker", "marker_choice": None, "latency_ms": 0.0}

    if _agent is None:
        ensure_loaded_async()
        # Never place map markers without Laya neural active
        return {
            "ok": True,
            "engine": "laya-heuristic",
            "mode": "marker",
            "marker_choice": None,
            "latency_ms": 0.0,
        }

    hp = float(payload.get("hp", 100.0))
    has_gun = bool(payload.get("has_gun", True))
    has_potion = bool(payload.get("has_potion", False))
    outside_safe = bool(payload.get("outside_safe", False))
    zone_shrinking = bool(payload.get("zone_shrinking", False))
    reason = str(payload.get("reason") or "strategic_next")

    criteria = {}
    by_id = {}
    opt_lines = []
    for idx, c in enumerate(candidates[:6]):
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or f"opt_{idx}")
        kind = str(c.get("kind") or "explore")
        dist_m = float(c.get("dist_m", 0.0))
        desc = str(c.get("desc") or f"{kind} at {dist_m:.0f}m")
        criteria[cid] = desc
        by_id[cid] = c
        opt_lines.append(f"- {cid}: {desc}")

    if not criteria:
        return {"ok": True, "engine": "laya-multilingual", "mode": "marker", "marker_choice": None, "latency_ms": 0.0}

    summary = (
        f"Battle Royale strategic map planning (trigger: {reason}). "
        f"Player HP: {hp:.0f}%, armed: {'yes' if has_gun else 'no'}, healing potion: {'yes' if has_potion else 'no'}, "
        f"outside safe zone: {'yes' if outside_safe else 'no'}, zone shrinking: {'yes' if zone_shrinking else 'no'}. "
        f"Choose the single best strategic map destination pin from these options:\n" + "\n".join(opt_lines)
    )
    questions = {
        "marker": {
            "type": "choice",
            "instructions": (
                "Choose the highest-value, safest and most strategic next map waypoint for this Battle Royale player. "
                "Prioritize safe_zone if outside the zone, supply_drop or loot_poi when needing gear/heals, "
                "or open exploration/hunt sectors when already well geared."
            ),
            "criteria": criteria,
        }
    }

    t0 = time.time()
    with _agent_lock:
        if _agent is None:
            return {"ok": True, "engine": "laya-heuristic", "mode": "marker", "marker_choice": None, "latency_ms": 0.0}
        res = _agent.predict(summary, questions)
    dt_ms = (time.time() - t0) * 1000.0

    ans = (res.get("answers") or {}).get("marker") or {}
    choice = str(ans.get("choice") or next(iter(by_id.keys())))
    if choice not in by_id:
        choice = next(iter(by_id.keys()))
    picked = by_id[choice]
    conf = float(ans.get("answer_confidence") or ans.get("confidence") or 0.0)
    return {
        "ok": True,
        "engine": "laya-multilingual",
        "mode": "marker",
        "role": "marker",
        "tactic": choice,
        "marker_choice": choice,
        "marker_kind": str(picked.get("kind") or choice),
        "marker_x": float(picked.get("x", 0.0)),
        "marker_y": float(picked.get("y", 0.0)),
        "marker_reason": reason,
        "confidence": round(conf, 4),
        "latency_ms": round(dt_ms, 1),
    }


def _decide_intervene(payload: dict) -> dict:
    """Emergency Laya intervention for >10s idle/looping or heavy sudden damage."""
    trigger = str(payload.get("trigger") or "stuck_10s")
    hp = float(payload.get("hp", 100.0))
    hp_drop = float(payload.get("hp_drop_4s", 0.0))
    under_fire = bool(payload.get("under_fire", False))
    has_los = bool(payload.get("has_los", False))
    has_potion = bool(payload.get("has_potion", False))
    outside_safe = bool(payload.get("outside_safe", False))
    enemy_dist = float(payload.get("enemy_dist_m", 999.0))
    candidates = payload.get("candidates") if isinstance(payload.get("candidates"), list) else []

    def _pick_reloc_cand(action: str) -> dict | None:
        if not candidates:
            return None
        preferred_kinds = (
            ("safe_zone", "escape_open", "explore_sector")
            if action in ("rotate_zone", "evasive_retreat", "take_cover_heal")
            else ("escape_open", "loot_poi", "explore_sector", "safe_zone")
        )
        for pk in preferred_kinds:
            for c in candidates:
                if isinstance(c, dict) and str(c.get("kind") or c.get("id") or "") == pk:
                    return c
        return candidates[0] if isinstance(candidates[0], dict) else None

    if _agent is None:
        ensure_loaded_async()
        if trigger == "heavy_damage":
            if outside_safe:
                action = "rotate_zone"
            elif has_potion and hp < 65.0:
                action = "take_cover_heal"
            elif enemy_dist < 10.0 and hp > 45.0 and has_los:
                action = "counter_attack"
            else:
                action = "evasive_retreat"
        else:
            action = "rotate_zone" if outside_safe else "relocate_escape"
        picked = _pick_reloc_cand(action)
        return {
            "ok": True,
            "engine": "laya-heuristic",
            "mode": "intervene",
            "role": "intervene",
            "tactic": action,
            "trigger": trigger,
            "marker_choice": None,  # Map pins strictly require Laya neural
            "reloc_x": float(picked.get("x", 0.0)) if picked else None,
            "reloc_y": float(picked.get("y", 0.0)) if picked else None,
            "confidence": 0.90,
            "latency_ms": 0.0,
        }

    summary = (
        f"URGENT INTERVENTION ({trigger}): "
        f"HP={hp:.0f}% (lost {hp_drop:.0f}% in 4s), under fire={'yes' if under_fire else 'no'}, "
        f"enemy visible={'yes' if has_los else 'no'} at {enemy_dist:.1f}m, "
        f"healing potion={'yes' if has_potion else 'no'}, outside safe zone={'yes' if outside_safe else 'no'}. "
    )
    if trigger == "stuck_10s":
        summary += "Character has been motionless/blocked in the same spot for over 10 seconds! Must break out and relocate."
    elif trigger == "loop_10s":
        summary += "Character has been pacing/looping repetitively in the same small area for over 10 seconds! Must abandon this area and relocate."
    else:
        summary += "Character is taking heavy sudden damage! Must immediately survive, break LOS/heal, retreat, or counter-attack."

    t0 = time.time()
    with _agent_lock:
        if _agent is None:
            return {"ok": True, "engine": "laya-heuristic", "mode": "intervene", "role": "intervene", "tactic": "relocate_escape", "marker_choice": None, "confidence": 0.9, "latency_ms": 0.0}
        res = _agent.predict(summary, INTERVENE_QUESTIONS)
    dt_ms = (time.time() - t0) * 1000.0

    ans = (res.get("answers") or {}).get("action") or {}
    action = str(ans.get("choice") or "relocate_escape")
    conf = float(ans.get("answer_confidence") or ans.get("confidence") or 0.0)
    picked = _pick_reloc_cand(action)
    out = {
        "ok": True,
        "engine": "laya-multilingual",
        "mode": "intervene",
        "role": "intervene",
        "tactic": action,
        "trigger": trigger,
        "confidence": round(conf, 4),
        "latency_ms": round(dt_ms, 1),
    }
    if picked is not None:
        out["marker_choice"] = str(picked.get("id") or picked.get("kind") or action)
        out["marker_kind"] = str(picked.get("kind") or action)
        out["marker_x"] = float(picked.get("x", 0.0))
        out["marker_y"] = float(picked.get("y", 0.0))
        out["reloc_x"] = out["marker_x"]
        out["reloc_y"] = out["marker_y"]
    return out


def _decide_heli_jump(payload: dict) -> dict:
    """Let Laya neural decide the exact moment to jump from the transport helicopter."""
    dist_m = float(payload.get("dist_m", 999.0))
    min_dist_m = float(payload.get("min_dist_m", dist_m))
    closing = bool(payload.get("closing", True))
    passed_closest = bool(payload.get("passed_closest", False))
    remain_s = float(payload.get("remain_s", 20.0))
    drop_kind = str(payload.get("drop_kind") or "drop_zone")
    marker_placed = bool(payload.get("marker_placed", False))

    if _agent is None:
        ensure_loaded_async()
        should_jump = (dist_m <= 95.0) or passed_closest or (remain_s <= 3.8)
        choice = "jump_now" if should_jump else "stay_fly"
        return {
            "ok": True,
            "engine": "laya-heuristic",
            "mode": "heli_jump",
            "role": "heli",
            "tactic": choice,
            "confidence": 0.90,
            "latency_ms": 0.0,
        }

    trend = "moving away past closest point" if passed_closest else ("approaching closer" if closing else "holding distance")
    summary = (
        f"Battle Royale helicopter flight toward marked landing zone ({drop_kind}, marker_placed={'yes' if marker_placed else 'no'}). "
        f"Distance to drop target: {dist_m:.0f}m (closest so far: {min_dist_m:.0f}m, trend: {trend}). "
        f"Remaining flight time before auto-eject: {remain_s:.1f}s."
    )
    t0 = time.time()
    with _agent_lock:
        if _agent is None:
            choice = "jump_now" if ((dist_m <= 95.0) or passed_closest or (remain_s <= 3.8)) else "stay_fly"
            return {"ok": True, "engine": "laya-heuristic", "mode": "heli_jump", "role": "heli", "tactic": choice, "confidence": 0.9, "latency_ms": 0.0}
        res = _agent.predict(summary, HELI_JUMP_QUESTIONS)
    dt_ms = (time.time() - t0) * 1000.0

    ans = (res.get("answers") or {}).get("jump") or {}
    choice = str(ans.get("choice") or "stay_fly")
    conf = float(ans.get("answer_confidence") or ans.get("confidence") or 0.0)
    return {
        "ok": True,
        "engine": "laya-multilingual",
        "mode": "heli_jump",
        "role": "heli",
        "tactic": choice,
        "confidence": round(conf, 4),
        "latency_ms": round(dt_ms, 1),
    }


def decide(payload: dict) -> dict:
    mode = str(payload.get("mode") or "tactic").lower()
    if mode in ("marker", "drop_zone"):
        return _decide_marker(payload)
    if mode == "heli_jump":
        return _decide_heli_jump(payload)
    if mode == "intervene":
        return _decide_intervene(payload)
    role = str(payload.get("role") or "ally").lower()
    hp = float(payload.get("hp", 100.0))
    if hp > 100.0:
        hp = hp / 100.0
    ally_hp = float(payload.get("ally_hp", 100.0))
    if ally_hp > 100.0:
        ally_hp = ally_hp / 100.0
    player_hp = float(payload.get("player_hp", 100.0))
    if player_hp > 100.0:
        player_hp = player_hp / 100.0
    ally_dist = float(payload.get("ally_dist_m", 0.0))
    enemy_dist = float(payload.get("enemy_dist_m", 999.0))
    chat = str(payload.get("chat") or "").strip()

    # Strategic Battle Royale telemetry (honest perception: no wallhack!)
    has_los = bool(payload.get("has_los", enemy_dist < 40.0))
    last_seen_age = float(payload.get("last_seen_age_s", 999.0))
    last_seen_dist = float(payload.get("last_seen_dist_m", 999.0))
    outside_safe = bool(payload.get("outside_safe", False))
    zone_shrinking = bool(payload.get("zone_shrinking", False))
    zone_wait_s = float(payload.get("zone_wait_s", 999.0))
    zone_dist_m = float(payload.get("zone_dist_m", 0.0))
    poi_dist_m = float(payload.get("poi_dist_m", 999.0))
    poi_type = str(payload.get("poi_type") or "none")
    ammo = int(payload.get("ammo", 20))
    has_potion = bool(payload.get("has_potion", False))
    enemy_is_human = bool(payload.get("enemy_is_human", False))
    under_fire = bool(payload.get("under_fire", False))
    has_gun = bool(payload.get("has_gun", True))
    alive_players = int(payload.get("alive_players", 16))
    personality = str(payload.get("style") or "balanced")  # sniper / hunter / ambusher / looter

    # Build a neutral, factual, unbiased Battle Royale observation so Laya's mmBERT encoder
    # genuinely evaluates trade-offs instead of parroting hardcoded if/elif rules!
    if role == "enemy":
        phase = "endgame_duel" if alive_players <= 2 else ("late_game" if alive_players <= 5 else "mid_early_game")
        zone_str = (
            f"OUTSIDE safe zone ({zone_dist_m:.0f}m to safety, "
            f"{'hazard shrinking NOW' if zone_shrinking else f'hazard closes in {zone_wait_s:.0f}s'})"
            if outside_safe
            else "safely inside play area (no zone travel needed)"
        )
        if has_los:
            questions = ENEMY_COMBAT_QUESTIONS
            summary = (
                f"Battle Royale combat ({phase}, {alive_players} players alive, style={personality}). "
                f"Target: {'human player' if enemy_is_human else 'rival'} visible at {enemy_dist:.1f}m (enemy HP {player_hp:.0f}%). "
                f"Self: HP {hp:.0f}%, under fire={'yes' if under_fire else 'no'}, "
                f"weapon={'armed (' + str(ammo) + ' ammo)' if has_gun else 'unarmed (melee only)'}, "
                f"healing potion={'ready' if has_potion else 'none'}. "
                f"Zone: {zone_str}."
            )
        else:
            questions = ENEMY_STRAT_QUESTIONS
            poi_str = f"{poi_type} at {poi_dist_m:.0f}m" if poi_type != "none" and poi_dist_m < 400.0 else "no nearby loot POI"
            intel_str = (
                f"rival last seen {last_seen_age:.1f}s ago at {last_seen_dist:.1f}m"
                if last_seen_age < 25.0
                else "no recent enemy sightings"
            )
            summary = (
                f"Battle Royale macro strategy ({phase}, {alive_players} players alive, style={personality}). "
                f"Self: HP {hp:.0f}%, weapon={'armed (' + str(ammo) + ' ammo)' if has_gun else 'unarmed'}, "
                f"healing potion={'ready' if has_potion else 'none'}. "
                f"Zone: {zone_str}. Nearest objective: {poi_str}. Enemy intel: {intel_str}."
            )
    else:
        summary = (
            f"Role: cooperative squad teammate. "
            f"My HP: {hp:.0f}%. Teammate HP: {ally_hp:.0f}%. "
            f"Teammate distance: {ally_dist:.1f} meters. "
            f"Nearest enemy distance: {enemy_dist:.1f} meters."
        )
        if chat:
            summary += f" Teammate chat command: \"{chat}\"."
        questions = ALLY_QUESTIONS

    if _agent is None:
        ensure_loaded_async()
        return _heuristic_decide(role, payload, hp, ally_hp, ally_dist, enemy_dist, chat)

    t0 = time.time()
    with _agent_lock:
        if _agent is None:
            return _heuristic_decide(role, payload, hp, ally_hp, ally_dist, enemy_dist, chat)
        res = _agent.predict(summary, questions)
    dt_ms = (time.time() - t0) * 1000.0

    answers = res.get("answers") or {}
    ans = answers.get("tactic") or {}
    raw_tactic = str(ans.get("choice") or ("hunt" if role == "enemy" else "follow"))
    tactic = {"sniper": "snipe", "cover": "take_cover"}.get(raw_tactic, raw_tactic)
    conf = float(ans.get("answer_confidence") or ans.get("confidence") or 0.0)
    probs = ans.get("probabilities") or {}
    res_ans = answers.get("resource") or {}
    resource_advice = str(res_ans.get("choice") or "conserve")

    return {
        "ok": True,
        "engine": "laya-multilingual",
        "role": role,
        "tactic": tactic,
        "resource": resource_advice,
        "confidence": round(conf, 4),
        "probabilities": {k: round(float(v), 4) for k, v in probs.items()},
        "reply_pt": ALLY_REPLIES_PT.get(tactic, "") if role == "ally" else "",
        "latency_ms": round(dt_ms, 1),
    }


class BrainHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code: int, obj: dict):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            self._send_json(200, {
                "ok": True,
                "ready": True,
                "enabled": _enabled,
                "loading": _loading,
                "neural": _agent is not None,
                "model_available": bool(_model_dir and os.path.isdir(_model_dir)),
            })
            return
        self._send_json(404, {"ok": False})

    def do_POST(self):
        if self.path == "/state":
            try:
                ln = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(ln) if ln > 0 else b"{}"
                payload = json.loads(body.decode("utf-8", errors="replace"))
                enabled = bool(payload.get("enabled", False)) if isinstance(payload, dict) else False
                status = ensure_loaded_async() if enabled else unload_laya()
                self._send_json(200, {"ok": True, "enabled": enabled, "status": status, "neural": _agent is not None})
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
            return
        if self.path != "/decide":
            self._send_json(404, {"ok": False})
            return
        try:
            ln = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(ln) if ln > 0 else b"{}"
            payload = json.loads(body.decode("utf-8", errors="replace"))
            out = decide(payload if isinstance(payload, dict) else {})
            print(
                f"[LayaBrain] mode={out.get('mode', 'tactic')} engine={out.get('engine', '?')} "
                f"role={out.get('role', '?')} tactic={out.get('tactic', out.get('marker_choice'))} "
                f"conf={float(out.get('confidence', 0.0)):.2f} ({float(out.get('latency_ms', 0.0)):.0f}ms) "
                f"chat={payload.get('chat', '')!r}",
                flush=True,
            )
            self._send_json(200, out)
        except Exception as e:
            self._send_json(500, {"ok": False, "error": str(e)})


class ThreadedTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    global _model_dir
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18099)
    parser.add_argument("--model", default=os.environ.get("LAYA_MODEL_DIR", DEFAULT_MODEL_DIR))
    parser.add_argument("--eager", action="store_true", help="Preload neural model immediately on startup")
    args = parser.parse_args()

    _model_dir = args.model
    has_model = bool(_model_dir and os.path.isdir(_model_dir))
    if args.eager:
        ensure_loaded_async()
    elif has_model:
        print(
            f"[LayaBrain] Standby mode (0% CPU/GPU): neural model detected at {_model_dir}; "
            "will load on demand only when Laya is switched ON in-game.",
            flush=True,
        )
    else:
        print(
            "[LayaBrain] Standby mode (heuristic ready; run Setup Laya.bat to install optional neural model).",
            flush=True,
        )
    with ThreadedTCPServer((args.host, args.port), BrainHandler) as srv:
        print(f"[LayaBrain] Listening on http://{args.host}:{args.port}", flush=True)
        srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
