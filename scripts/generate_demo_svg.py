#!/usr/bin/env python3
"""Generate zero-dependency animated docs/demo.svg for MemIR-MCP README.

Shows the complete end-to-end AI workflow after a user sends a prompt:
  Step 1: Prompt -> AI calls read-only cm_read(op="map") -> MemIR v2 folds 292 junk files (RAM-cached)
  Step 2: Camera zooms 2.55x into ApplyDamage -> cm_read(impact:) traces 2-hop callers + !RULE/!BUG
  Step 3: AI switches to py_exec -> atomic 2-file patch + pytest verify + .memir/checkpoint.ir
  Step 4: AI replies with verified fix + clear breakdown of cm_read, MemIR v2 & py_exec

Pure CSS @keyframes + SVG (zero JavaScript, zero external fonts) for 100% compatibility
inside GitHub README <img> tags across Chrome, Edge, Firefox, and Safari.
"""

from html import escape
from pathlib import Path

OUT_PATH = Path(__file__).resolve().parent.parent / "docs" / "demo.svg"
DUR = "18s"


def txt(
    x,
    y,
    content,
    cls="mono",
    size=11.0,
    fill="#e6edf3",
    weight="400",
    anchor="start",
    extra="",
):
    ex = f" {extra}" if extra else ""
    return (
        f'<text x="{x}" y="{y}" class="{cls}" font-size="{size}" '
        f'fill="{fill}" font-weight="{weight}" text-anchor="{anchor}"{ex}>'
        f"{escape(content)}</text>"
    )


def box(x, y, w, h, fill="#161b22", stroke="#30363d", rx=6, dash="", sw=1.2, cls="", extra=""):
    d = f' stroke-dasharray="{dash}"' if dash else ""
    c = f' class="{cls}"' if cls else ""
    ex = f" {extra}" if extra else ""
    return (
        f'<rect{c} x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="{sw}"{d}{ex}/>'
    )


def bezier(x1, y1, x2, y2, stroke="#30363d", sw=1.5, dash="", cls="", path_len=False, extra=""):
    mx = (x1 + x2) / 2
    d = f' stroke-dasharray="{dash}"' if dash else ""
    c = f' class="{cls}"' if cls else ""
    pl = ' pathLength="100"' if path_len else ""
    ex = f" {extra}" if extra else ""
    return (
        f'<path{c} d="M {x1} {y1} C {mx} {y1}, {mx} {y2}, {x2} {y2}" '
        f'fill="none" stroke="{stroke}" stroke-width="{sw}" stroke-linecap="round"{d}{pl}{ex}/>'
    )


def anchor_wrap(cx, cy, cls, inner):
    """Wrap elements so CSS transform operates cleanly around (cx, cy) on every browser."""
    return (
        f'<g transform="translate({cx}, {cy})">'
        f'<g class="{cls}">'
        f'<g transform="translate({-cx}, {-cy})">'
        f"{inner}"
        f"</g></g></g>"
    )


def build_code_lines(prefix, x_base, y_start, lines, line_h=20):
    """Render indented monospace lines using explicit pixel offsets (prevents XML whitespace collapse)."""
    out = []
    for i, (indent, text, color, weight) in enumerate(lines):
        out.append(
            f'<g class="{prefix}-{i}">'
            f'{txt(x_base + indent * 11, y_start + i * line_h, text, size=10.3, fill=color, weight=weight)}'
            f"</g>"
        )
    return "\n      ".join(out)


def stage_stagger_css(prefix, count, t_start, t_end, step_pct=0.85, fade_in=1.1, fade_out=1.2):
    rules = []
    for i in range(count):
        s0 = t_start + i * step_pct
        s1 = min(s0 + fade_in, t_end - fade_out - 0.3)
        e0 = max(s1 + 0.3, t_end - fade_out)
        e1 = min(t_end, 99.6)
        kf = f"kf_{prefix}_{i}"
        if s0 <= 0.2:
            rules.append(
                f".{prefix}-{i}{{animation:{kf} {DUR} cubic-bezier(0.22,1,0.36,1) infinite;}}"
                f"@keyframes {kf}{{0%{{opacity:0;transform:translateY(5px);}}"
                f"{s1:.2f}%,{e0:.2f}%{{opacity:1;transform:translateY(0);}}"
                f"{e1:.2f}%,100%{{opacity:0;transform:translateY(-3px);}}}}"
            )
        else:
            rules.append(
                f".{prefix}-{i}{{opacity:0;animation:{kf} {DUR} cubic-bezier(0.22,1,0.36,1) infinite;}}"
                f"@keyframes {kf}{{0%,{s0:.2f}%{{opacity:0;transform:translateY(5px);}}"
                f"{s1:.2f}%,{e0:.2f}%{{opacity:1;transform:translateY(0);}}"
                f"{e1:.2f}%,100%{{opacity:0;transform:translateY(-3px);}}}}"
            )
    return "\n    ".join(rules)


def build_svg() -> str:
    # Left viewport clipped box: x=17..555 (w=538), y=133..511 (h=378) -> center (286, 322)
    # ------------------------------------------------------------------
    # WORLD 1 (Step 1: Raw 306F -> Laser Scan -> Pruned LOD 0 Map)
    # ------------------------------------------------------------------
    noise_branches = [
        (154, "assets/ui_icons/ (94F)", "#1f1418", "#7d2e2b", "#ff7b72", 0),
        (198, "vendor/packages/ (112F)", "#1f1418", "#7d2e2b", "#ff7b72", 1),
        (242, "maps/lobby_props/ (68F)", "#1f1418", "#7d2e2b", "#ff7b72", 2),
        (366, "config/locale/ (10F)", "#151a22", "#30363d", "#8b949e", 3),
        (410, "scripts/build_ci/ (5F)", "#151a22", "#30363d", "#8b949e", 4),
        (454, "package-lock & .lock (3F)", "#1f1418", "#7d2e2b", "#ff7b72", 5),
    ]

    noise_elems = []
    for by, label, bfill, bstroke, tfill, idx in noise_branches:
        cy = by + 15
        branch_svg = (
            bezier(142, 322, 178, cy, stroke=bstroke, sw=1.3, cls=f"nwire-{idx}", path_len=True)
            + box(178, by, 182, 30, bfill, bstroke, rx=6, sw=1.15)
            + txt(189, by + 19, label, size=10.1, fill=tfill, weight="500")
        )
        noise_elems.append(anchor_wrap(269, cy, f"noise-{idx}", branch_svg))

    unindexed_elems = []
    for sy, slabel in [
        (264, "CombatService.luau ?"),
        (307, "BuffManager.luau ?"),
        (350, "+12 unindexed files..."),
    ]:
        unindexed_elems.append(
            bezier(360, 322, 390, sy + 14, stroke="#30363d", sw=1.15, dash="3,3")
            + box(390, sy, 148, 28, "#10151d", "#2a313c", rx=5)
            + txt(399, sy + 18, slabel, size=9.9, fill="#7d8590")
        )

    combat_raw = (
        bezier(142, 322, 178, 322, stroke="#38bdf8", sw=1.9, cls="w-target-raw", path_len=True)
        + box(178, 306, 182, 32, "#102336", "#38bdf8", rx=6, sw=1.5)
        + txt(189, 326, "src/combat/ (14F) [target]", size=10.2, fill="#79c0ff", weight="600")
    )

    # Pruned LOD 0 overlay inside World 1 (appears right behind the laser sweep!)
    folded_top = anchor_wrap(
        358,
        178,
        "s1-fold-top",
        bezier(142, 322, 178, 178, stroke="#30363d", sw=1.2, dash="4,3")
        + box(178, 160, 358, 36, "#12171f", "#30363d", rx=7, dash="4,3", sw=1.15)
        + txt(193, 182, "[+] 292 junk & lock files folded  (skipped by MemIR)", size=10.2, fill="#8b949e", weight="500"),
    )
    folded_bot = anchor_wrap(
        358,
        452,
        "s1-fold-bot",
        bezier(142, 322, 178, 452, stroke="#30363d", sw=1.2, dash="4,3")
        + box(178, 436, 358, 32, "#12171f", "#30363d", rx=7, dash="4,3", sw=1.15)
        + txt(193, 456, "[+] src/ai, src/world headers indexed (line counts)", size=10.1, fill="#8b949e", weight="500"),
    )

    combat_pruned = (
        bezier(142, 322, 178, 322, stroke="#2ea043", sw=2.1)
        + box(178, 301, 114, 42, "#0f2419", "#3fb950", rx=7, sw=1.6)
        + txt(235, 320, "src/combat/", size=10.8, fill="#7ee787", weight="700", anchor="middle")
        + txt(235, 335, "14F · hot", size=9.2, fill="#56d364", weight="500", anchor="middle")
    )

    # 3 Ranked Hot Nodes (center of ApplyDamage card is (432, 255))
    hot_node_0 = (
        bezier(292, 322, 326, 255, stroke="#3fb950", sw=2.1, cls="hot-wire-0", path_len=True)
        + bezier(292, 322, 326, 255, stroke="#7ee787", sw=2.4, cls="hot-pulse-0", path_len=True)
        + anchor_wrap(
            432,
            255,
            "hot-card-0",
            '<circle cx="432" cy="255" r="88" fill="url(#glow-emerald)" opacity="0.55"/>'
            + box(326, 227, 212, 56, "#10281c", "#3fb950", rx=8, sw=1.8)
            + '<circle cx="523" cy="241" r="3.6" fill="#56d364"/>'
            + '<circle cx="523" cy="241" r="3.6" fill="none" stroke="#56d364" stroke-width="1.3" class="radar-ring"/>'
            + txt(337, 249, "* CombatService:ApplyDamage", size=10.5, fill="#7ee787", weight="700")
            + txt(337, 268, "L42-88 · hot 10 · 4in / 2out", size=9.6, fill="#a5d6ff", weight="500"),
        )
    )
    hot_node_1 = (
        bezier(292, 322, 326, 322, stroke="#2ea043", sw=1.6, cls="hot-wire-1", path_len=True)
        + anchor_wrap(
            432,
            322,
            "hot-card-1",
            box(326, 297, 212, 48, "#101f19", "#2ea043", rx=7, sw=1.35)
            + txt(337, 317, "* BuffManager:CalcMitigation", size=10.3, fill="#7ee787", weight="600")
            + txt(337, 334, "L19-54 · hot 7 · 3in / 1out", size=9.4, fill="#8b949e", weight="500"),
        )
    )
    hot_node_2 = (
        bezier(292, 322, 326, 383, stroke="#238636", sw=1.3, cls="hot-wire-2", path_len=True)
        + anchor_wrap(
            432,
            383,
            "hot-card-2",
            box(326, 359, 212, 46, "#0f1918", "#238636", rx=7, sw=1.2)
            + txt(337, 378, "• ShieldState:Absorb", size=10.3, fill="#c9d1d9", weight="600")
            + txt(337, 394, "L12-39 · hot 4 · 2in / 0out", size=9.4, fill="#8b949e", weight="500"),
        )
    )

    # Golden lock-on reticle on ApplyDamage (326, 227, 212, 56) right before dive-in zoom
    # Focal point (432, 255) relative to viewport center (286, 322): px=+146, py=-67
    # At scale(2.55): tx = -2.55 * 146 = -372px, ty = -2.55 * (-67) = +171px!
    reticle = anchor_wrap(
        432,
        255,
        "reticle-lock",
        '<path d="M 320 243 L 320 221 L 342 221 '
        'M 522 221 L 544 221 L 544 243 '
        'M 320 267 L 320 289 L 342 289 '
        'M 522 289 L 544 289 L 544 267" '
        'fill="none" stroke="#f2cc60" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>'
        + box(434, 204, 108, 17, "#261d0e", "#f2cc60", rx=4.5, sw=1.0)
        + txt(488, 215.5, "AI LOCKS TARGET", cls="sans", size=8.5, fill="#f2cc60", weight="700", anchor="middle"),
    )

    world_1_inner = f"""
      <rect x="-240" y="-140" width="1060" height="880" fill="url(#dot-grid)"/>
      <circle cx="260" cy="320" r="200" fill="url(#glow-red)" class="s1-raw"/>
      <circle cx="420" cy="280" r="190" fill="url(#glow-emerald)" class="s1-pruned"/>

      {"".join(noise_elems)}
      <g class="s1-raw">
        {"".join(unindexed_elems)}
        {combat_raw}
      </g>

      {folded_top}
      {folded_bot}
      <g class="s1-pruned">
        {combat_pruned}
      </g>
      {hot_node_0}
      {hot_node_1}
      {hot_node_2}
      {reticle}

      <!-- Root Repo Node with generous left margin (x=38) so push-in never clips it -->
      <g class="s1-raw">
        {box(38, 301, 104, 42, "#161b22", "#8b949e", rx=7, sw=1.4)}
        {txt(90, 320, "repo/", size=11.3, fill="#e6edf3", weight="700", anchor="middle")}
        {txt(90, 335, "306 files", size=9.4, fill="#ffa198", weight="600", anchor="middle")}
      </g>
      <g class="s1-pruned">
        {box(38, 301, 104, 42, "#0f2419", "#3fb950", rx=7, sw=1.6)}
        {txt(90, 320, "repo/", size=11.3, fill="#7ee787", weight="700", anchor="middle")}
        {txt(90, 335, "LOD 0 · 8.6KB", size=9.1, fill="#a5d6ff", weight="600", anchor="middle")}
      </g>
    """

    # ------------------------------------------------------------------
    # WORLD 23 (Step 2: 1-Hop Bowtie + Explicit Role Labels -> Step 3: Live Patch & Test)
    # ------------------------------------------------------------------
    callers = [
        (162, "WaveRunner.luau:114", False, 0),
        (204, "BossAI.luau:209", True, 1),
        (246, "TrapSystem.luau:77", False, 2),
        (288, "TurretAI.luau:51", False, 3),
    ]

    caller_elems = []
    for cy, clabel, is_edited, idx in callers:
        mid_y = cy + 17
        wire_a = bezier(208, 258, 178, mid_y, stroke="#d29922", sw=1.75, cls=f"cw-{idx}", path_len=True)
        pulse_a = bezier(178, mid_y, 208, 258, stroke="#f2cc60", sw=2.3, cls=f"cpulse-{idx}", path_len=True)
        card_a = anchor_wrap(
            103,
            mid_y,
            f"ccard-{idx}",
            box(28, cy, 150, 34, "#1d1810", "#d29922", rx=6.5, sw=1.4)
            + txt(38, cy + 21, "<- " + clabel, size=10.0, fill="#f2cc60", weight="600"),
        )
        caller_elems.append(wire_a + pulse_a + card_a)
        if is_edited:
            wire_ok = bezier(208, 258, 178, mid_y, stroke="#3fb950", sw=2.2, cls="s3-ok")
            pulse_ok = bezier(178, mid_y, 208, 258, stroke="#7ee787", sw=2.5, cls="s3-pulse", path_len=True)
            card_ok = anchor_wrap(
                103,
                mid_y,
                "s3-ok-pop",
                box(28, cy, 150, 34, "#0f291c", "#3fb950", rx=6.5, sw=1.8)
                + txt(38, cy + 21, "[OK] " + clabel, size=10.0, fill="#7ee787", weight="700"),
            )
            caller_elems.append(wire_ok + pulse_ok + card_ok)

    callees = [
        (206, "BuffManager", ":CalcMitigation", 0),
        (268, "ShieldState", ":Absorb", 1),
    ]
    callee_elems = []
    for ry, mname, fname, idx in callees:
        mid_y = ry + 23
        wire_b = bezier(364, 258, 396, mid_y, stroke="#388bfd", sw=1.7, cls=f"rw-{idx}", path_len=True)
        pulse_b = bezier(364, 258, 396, mid_y, stroke="#79c0ff", sw=2.2, cls=f"rpulse-{idx}", path_len=True)
        card_b = anchor_wrap(
            469,
            mid_y,
            f"rcard-{idx}",
            box(396, ry, 146, 46, "#101b29", "#388bfd", rx=6.5, sw=1.4)
            + txt(407, ry + 19, mname, size=10.2, fill="#79c0ff", weight="600")
            + txt(407, ry + 35, fname, size=10.4, fill="#e6edf3", weight="600"),
        )
        wire_ok = bezier(364, 258, 396, mid_y, stroke="#3fb950", sw=1.9, cls="s3-ok")
        card_ok = anchor_wrap(
            469,
            mid_y,
            "s3-ok",
            box(396, ry, 146, 46, "#0f2419", "#3fb950", rx=6.5, sw=1.5)
            + txt(407, ry + 19, mname, size=10.2, fill="#7ee787", weight="600")
            + txt(407, ry + 35, fname, size=10.4, fill="#ffffff", weight="600"),
        )
        callee_elems.append(wire_b + pulse_b + card_b + wire_ok + card_ok)

    # Explicit Visual Role Labels above the 3 columns of the Bowtie ("cái này làm cái gì"!)
    role_headers = (
        '<g class="bowtie-labels">'
        + box(28, 140, 150, 17, "#241c0f", "#7a5817", rx=4, sw=0.9)
        + txt(103, 152, "WHO CALLS IT (4 SITES)", cls="sans", size=8.6, fill="#f2cc60", weight="700", anchor="middle")
        + '<g class="s2-only-tag">'
        + box(232, 195, 108, 17, "#241c0f", "#7a5817", rx=4, sw=0.9)
        + txt(286, 207, "BUG TARGET", cls="sans", size=8.6, fill="#f2cc60", weight="700", anchor="middle")
        + "</g>"
        + '<g class="s3-ok">'
        + box(224, 195, 124, 17, "#0f2a1d", "#3fb950", rx=4, sw=1.0)
        + txt(286, 207, "FIXED & VERIFIED", cls="sans", size=8.6, fill="#7ee787", weight="700", anchor="middle")
        + "</g>"
        + box(396, 182, 146, 17, "#111f31", "#26558f", rx=4, sw=0.9)
        + txt(469, 194, "WHAT IT CALLS (CALLEES)", cls="sans", size=8.5, fill="#79c0ff", weight="700", anchor="middle")
        + "</g>"
    )

    # Center Target Hub (ApplyDamage)
    hub_s2 = (
        '<circle cx="286" cy="258" r="102" fill="url(#glow-amber)" class="s2-glow"/>'
        + box(208, 217, 156, 82, "#231b0e", "#d29922", rx=10, sw=2.0)
        + txt(286, 240, "CombatService", size=10.8, fill="#f2cc60", weight="700", anchor="middle")
        + txt(286, 262, ":ApplyDamage", size=12.6, fill="#ffffff", weight="700", anchor="middle")
        + txt(286, 282, "L42-88 · 2-hop impact", size=9.6, fill="#c9d1d9", weight="500", anchor="middle")
    )
    hub_s3 = (
        '<circle cx="286" cy="258" r="115" fill="url(#glow-emerald)" class="s3-ok"/>'
        + anchor_wrap(
            286,
            258,
            "s3-shockwave",
            '<circle cx="286" cy="258" r="54" fill="none" stroke="#56d364" stroke-width="2.4"/>',
        )
        + anchor_wrap(
            286,
            258,
            "s3-ok-pop",
            box(208, 217, 156, 82, "#0f2a1d", "#3fb950", rx=10, sw=2.2)
            + txt(286, 240, "[OK] CombatService", size=10.6, fill="#7ee787", weight="700", anchor="middle")
            + txt(286, 262, ":ApplyDamage", size=12.6, fill="#ffffff", weight="700", anchor="middle")
            + txt(286, 282, "L42-88 · patched & green", size=9.5, fill="#7ee787", weight="600", anchor="middle"),
        )
    )

    # Attached Violet MemIR Session Memory Card with explicit role header & zero corner overlap!
    mem_card = anchor_wrap(
        286,
        358,
        "mem-card",
        '<line x1="286" y1="299" x2="286" y2="324" stroke="#a371f7" stroke-width="1.8"/>'
        + '<circle cx="286" cy="324" r="3.2" fill="#d2a8ff"/>'
        + box(184, 324, 210, 68, "#1a1326", "#a371f7", rx=8, sw=1.45)
        + '<rect x="185" y="325" width="208" height="19" rx="7" fill="#271c3b"/>'
        + txt(289, 338, "MEMIR MEMORY · PINNED RULES", cls="sans", size=8.4, fill="#d2a8ff", weight="700", anchor="middle")
        + txt(194, 361, "!RULE", size=9.6, fill="#d2a8ff", weight="700")
        + txt(232, 361, "clamp raw >= 0 pre-armor", size=9.6, fill="#e6edf3", weight="500")
        + txt(194, 380, "!BUG", size=9.6, fill="#ffa198", weight="700")
        + txt(232, 380, "boss crit shield overflow", size=9.6, fill="#ffa198", weight="500"),
    )

    # Step 2 helper note at bottom of left canvas (fades out when Step 3 Patch+Test card slides up)
    s2_bottom_hint = anchor_wrap(
        285,
        452,
        "s2-hint-card",
        box(28, 416, 514, 72, "#1c160d", "#7a5817", rx=8, sw=1.2)
        + txt(44, 439, "WHY THIS MATTERS: ZERO BLIND GREPPING", cls="sans", size=9.8, fill="#f2cc60", weight="700")
        + txt(44, 459, "AI got exact file:line callers + project rules in 1 read-only call.", cls="sans", size=11.0, fill="#e6edf3", weight="500")
        + txt(44, 476, "No 48-hit grep noise · No full-file dumps · Ready to patch safely.", cls="sans", size=10.3, fill="#8b949e", weight="500"),
    )

    # Step 3 Live Atomic Patch + Inline Pytest Card (slides up cleanly at y=406..496!)
    s3_patch_card = anchor_wrap(
        285,
        451,
        "s3-patch-card",
        box(28, 406, 514, 90, "#0d2219", "#3fb950", rx=9, sw=1.6)
        + '<rect x="29" y="407" width="512" height="22" rx="8" fill="#133324"/>'
        + txt(285, 422, "PY_EXEC ATOMIC TRANSACTION  ·  PATCH + INLINE TEST IN 1 TURN", cls="sans", size=9.1, fill="#7ee787", weight="700", anchor="middle")
        + '<line x1="312" y1="435" x2="312" y2="488" stroke="#224e38" stroke-width="1"/>'
        # Left side: exact micro-diff
        + txt(42, 446, "CombatService.luau & BossAI.luau:", cls="sans", size=9.8, fill="#a5d6ff", weight="700")
        + txt(42, 465, "- dmg = raw - armor", cls="mono", size=10.2, fill="#ffa198", weight="600")
        + txt(42, 483, "+ dmg = max(0, raw) - armor", cls="mono", size=10.2, fill="#7ee787", weight="700")
        # Right side: auto-verify result
        + txt(426, 448, "AUTO-VERIFY (pytest -q)", cls="sans", size=9.2, fill="#8b949e", weight="700", anchor="middle")
        + txt(426, 472, "26 / 26 PASSED", cls="sans", size=17.0, fill="#56d364", weight="800", anchor="middle")
        + txt(426, 487, "0.42s · checkpoint.ir saved", cls="mono", size=9.0, fill="#7ee787", weight="500", anchor="middle"),
    )

    world_23_inner = f"""
      <rect x="-240" y="-140" width="1060" height="880" fill="url(#dot-grid)"/>
      {role_headers}
      {"".join(caller_elems)}
      {"".join(callee_elems)}
      {mem_card}
      {hub_s2}
      {hub_s3}
      {s2_bottom_hint}
      {s3_patch_card}
    """

    # ------------------------------------------------------------------
    # STEP 4 OVERLAY ON LEFT VIEWPORT: AI REPLY + CLEAR 3-TOOL BREAKDOWN
    # ------------------------------------------------------------------
    s4_summary_overlay = anchor_wrap(
        286,
        322,
        "s4-overlay",
        # Glass backdrop card
        box(26, 144, 520, 356, "#0c121a", "#3fb950", rx=10, sw=1.5)
        # 1. AI Reply Bubble
        + box(40, 158, 492, 66, "#0f2419", "#2ea043", rx=8, sw=1.2)
        + '<circle cx="58" cy="177" r="7" fill="#238636"/>'
        + txt(58, 181, "✓", cls="sans", size=10.5, fill="#ffffff", weight="800", anchor="middle")
        + txt(74, 181, "AI AGENT REPLY TO YOU (DONE IN 2 TOOL CALLS)", cls="sans", size=9.8, fill="#7ee787", weight="700")
        + txt(48, 200, '"Fixed crit overflow in CombatService:ApplyDamage & BossAI:209.', cls="sans", size=10.7, fill="#f0f6fc", weight="500")
        + txt(52, 215, 'Verified all 4 call sites · 26/26 tests passed · 0 disk spills."', cls="sans", size=10.7, fill="#c9d1d9", weight="500")
        # 2. 4-Column A/B Savings Strip
        + box(40, 234, 492, 68, "#101824", "#263242", rx=8, sw=1.0)
        + '<line x1="163" y1="244" x2="163" y2="292" stroke="#243040" stroke-width="1"/>'
        + '<line x1="286" y1="244" x2="286" y2="292" stroke="#243040" stroke-width="1"/>'
        + '<line x1="409" y1="244" x2="409" y2="292" stroke="#243040" stroke-width="1"/>'
        + txt(101, 268, "-68.0%", cls="sans", size=19.0, fill="#56d364", weight="800", anchor="middle")
        + txt(101, 287, "Work Calls", cls="sans", size=9.8, fill="#8b949e", weight="600", anchor="middle")
        + txt(224, 268, "-42.1%", cls="sans", size=19.0, fill="#79c0ff", weight="800", anchor="middle")
        + txt(224, 287, "Token Quota", cls="sans", size=9.8, fill="#8b949e", weight="600", anchor="middle")
        + txt(347, 268, "-31.0%", cls="sans", size=19.0, fill="#d2a8ff", weight="800", anchor="middle")
        + txt(347, 287, "LLM Turns", cls="sans", size=9.8, fill="#8b949e", weight="600", anchor="middle")
        + txt(470, 268, "0 spills", cls="sans", size=18.0, fill="#7ee787", weight="800", anchor="middle")
        + txt(470, 287, "<= 8.8 KB Cap", cls="sans", size=9.8, fill="#8b949e", weight="600", anchor="middle")
        # 3. "WHAT EACH PART DID" — crystal-clear 3-row role legend!
        + txt(42, 323, "WHAT EACH COMPONENT DID FOR THE AI:", cls="sans", size=9.6, fill="#8b949e", weight="700")
        # Row A: cm_read
        + box(40, 332, 492, 46, "#0f1c2b", "#388bfd", rx=7, sw=1.1)
        + box(50, 344, 78, 22, "#132c47", "#58a6ff", rx=5, sw=1.0)
        + txt(89, 359, "cm_read", cls="mono", size=10.2, fill="#79c0ff", weight="700", anchor="middle")
        + txt(140, 352, "Read-Only Map, 2-Hop Impact & Session Dedup", cls="sans", size=10.8, fill="#f0f6fc", weight="700")
        + txt(140, 369, "Zero exec, SHA-1 repeat dedup, 749 resident tok (348 in --readonly).", cls="sans", size=9.8, fill="#9eb0c4", weight="400")
        # Row B: MemIR
        + box(40, 386, 492, 46, "#181326", "#a371f7", rx=7, sw=1.1)
        + box(50, 398, 78, 22, "#291c42", "#d2a8ff", rx=5, sw=1.0)
        + txt(89, 413, "MemIR v2", cls="mono", size=9.8, fill="#d2a8ff", weight="700", anchor="middle")
        + txt(140, 406, "ASCII Call-Graph, Section Maps & /compact Memory", cls="sans", size=10.8, fill="#f0f6fc", weight="700")
        + txt(140, 423, "Shrank 10.77 MB -> 8.59 KB & kept !RULE / checkpoint.ir across turns.", cls="sans", size=9.8, fill="#b7a9cc", weight="400")
        # Row C: py_exec
        + box(40, 440, 492, 46, "#0e2219", "#3fb950", rx=7, sw=1.1)
        + box(50, 452, 78, 22, "#133624", "#56d364", rx=5, sw=1.0)
        + txt(89, 467, "py_exec", cls="mono", size=10.2, fill="#7ee787", weight="700", anchor="middle")
        + txt(140, 460, "Persistent Python REPL (Edit + Test + Checkpoint)", cls="sans", size=10.8, fill="#f0f6fc", weight="700")
        + txt(140, 477, "Batched 2 file patches, pytest check & auto-saved checkpoint.ir.", cls="sans", size=9.8, fill="#9ec2ad", weight="400"),
    )

    # ------------------------------------------------------------------
    # RIGHT PANEL: COMPACT INDENTED MCP CALLS PER STEP (<= 44 chars/line)
    # ------------------------------------------------------------------
    c1_lines = [
        (0, '$ cm_read(op="map", cwd="/repo")', "#79c0ff", "700"),
        (0, "# readOnlyHint: true · 0 exec · dedup", "#56d364", "500"),
        (0, "@proj game | 306F -> 8.59KB (1,284x)", "#d2a8ff", "600"),
        (0, "F src/combat/CombatService.luau (184L)", "#7ee787", "700"),
        (1, "fn ApplyDamage(t, raw) L42-88 [hot:10]", "#e6edf3", "600"),
        (2, "< 4 callers  > CalcMitigation,Absorb", "#ffa657", "500"),
    ]
    c2_lines = [
        (0, '$ cm_read(op="map",', "#79c0ff", "700"),
        (2, 'pattern="impact:ApplyDamage")', "#79c0ff", "700"),
        (0, "-> WaveRunner:114 · BossAI:209 [edit]", "#f2cc60", "600"),
        (0, "-> TrapSystem:77  · TurretAI:51", "#f2cc60", "500"),
        (0, "!RULE clamp raw >= 0 pre-armor", "#d2a8ff", "600"),
        (0, "!BUG  boss crit shield overflow", "#ffa198", "600"),
    ]
    c3_lines = [
        (0, "$ py_exec (1 atomic round-trip)", "#56d364", "700"),
        (0, "apply_edits([", "#e6edf3", "400"),
        (1, '{"path": "CombatService.luau", ...},', "#a5d6ff", "400"),
        (1, '{"path": "BossAI.luau", ...}', "#a5d6ff", "400"),
        (0, '], verify="pytest -q")', "#e6edf3", "400"),
        (0, "[OK] 2 patched · 26/26 pass · @ckpt", "#56d364", "700"),
    ]
    c4_lines = [
        (0, "# Full Run Comparison (same 306F repo)", "#8b949e", "600"),
        (0, "Baseline : 9 calls · 7 turns · 74.2k", "#ffa198", "600"),
        (0, "MemIR-MCP: 2 calls · 4 turns · 42.9k", "#7ee787", "700"),
        (0, "# Footprint & Security Boundary:", "#8b949e", "500"),
        (0, "tools/list: 749 tok (348 --readonly)", "#79c0ff", "600"),
        (0, "py_exec   : disable via --readonly", "#d2a8ff", "600"),
    ]

    stagger_css = "\n    ".join([
        stage_stagger_css("c1", len(c1_lines), 10.6, 26.2, step_pct=1.0, fade_in=1.1, fade_out=0.8),
        stage_stagger_css("c2", len(c2_lines), 26.4, 51.8, step_pct=1.0, fade_in=1.1, fade_out=0.8),
        stage_stagger_css("c3", len(c3_lines), 52.0, 75.8, step_pct=0.95, fade_in=1.1, fade_out=0.8),
        stage_stagger_css("c4", len(c4_lines), 76.2, 98.4, step_pct=0.9, fade_in=1.1, fade_out=1.5),
    ])

    # Pre-scan raw baseline teaser lines inside right code box (0% -> 10.5%) before laser fires!
    raw_code_lines = [
        (0, "# AI receives your prompt...", "#8b949e", "600"),
        (0, "# Without MemIR-MCP (Baseline):", "#ffa198", "600"),
        (0, '$ grep "ApplyDamage" -> 48 noisy hits', "#f85149", "500"),
        (0, "$ read_file x6 -> context disk spill!", "#f85149", "500"),
        (0, "# With MemIR-MCP -> calling cm_read:", "#79c0ff", "700"),
        (0, ">>> Firing MemIR laser scan...", "#38bdf8", "700"),
    ]
    stagger_css += "\n    " + stage_stagger_css("c0", len(raw_code_lines), 0.3, 10.8, step_pct=0.95, fade_in=1.0, fade_out=0.8)

    # Collapse keyframes for the 6 noise branches during Step 1 laser scan (10% -> 14.5%)
    noise_css_parts = []
    collapse_dy = [64, 44, 24, -24, -44, -64]
    for i in range(6):
        t_in0 = 0.3 + i * 0.35
        t_in1 = t_in0 + 1.6
        t_pr0 = 10.6 + i * 0.28
        t_pr1 = t_pr0 + 2.6
        dy = collapse_dy[i]
        noise_css_parts.append(
            f".noise-{i}{{animation:kf_noise_{i} {DUR} cubic-bezier(0.22,1,0.36,1) infinite;}}"
            f"@keyframes kf_noise_{i}{{"
            f"0%,{t_in0:.2f}%{{opacity:0;transform:translateX(-12px) scale(0.96);}}"
            f"{t_in1:.2f}%,{t_pr0:.2f}%{{opacity:1;transform:translate(0,0) scale(1);}}"
            f"{t_pr1:.2f}%,97%{{opacity:0;transform:translate(-22px,{dy}px) scale(0.7,0.25);}}"
            f"100%{{opacity:0;transform:translateX(-12px) scale(0.96);}}}}"
            f".nwire-{i}{{stroke-dasharray:100;animation:kf_nwire_{i} {DUR} ease-out infinite;}}"
            f"@keyframes kf_nwire_{i}{{0%,{t_in0:.2f}%{{stroke-dashoffset:100;}}{t_in1+0.8:.2f}%,100%{{stroke-dashoffset:0;}}}}"
        )
    noise_css = "\n    ".join(noise_css_parts)

    # Staggered caller & callee wire-draw + energy comets in Step 2 (27% -> 34%)
    bowtie_css_parts = []
    for i in range(4):
        w0 = 27.6 + i * 0.9
        w1 = w0 + 2.3
        c0 = w0 + 0.9
        c1 = c0 + 1.9
        bowtie_css_parts.append(
            f".cw-{i}{{stroke-dasharray:100;animation:kf_cw_{i} {DUR} cubic-bezier(0.22,1,0.36,1) infinite;}}"
            f"@keyframes kf_cw_{i}{{0%,{w0:.2f}%{{stroke-dashoffset:100;opacity:0;}}{w0+0.25:.2f}%{{opacity:1;}}"
            f"{w1:.2f}%,98%{{stroke-dashoffset:0;opacity:1;}}100%{{stroke-dashoffset:100;opacity:0;}}}}"
            f".ccard-{i}{{opacity:0;animation:kf_ccard_{i} {DUR} cubic-bezier(0.22,1,0.36,1) infinite;}}"
            f"@keyframes kf_ccard_{i}{{0%,{c0:.2f}%{{opacity:0;transform:translateX(16px) scale(0.92);}}"
            f"{c1:.2f}%,98%{{opacity:1;transform:translateX(0) scale(1);}}100%{{opacity:0;}}}}"
            f".cpulse-{i}{{stroke-dasharray:16 84;opacity:0;animation:kf_cpulse_{i} {DUR} linear infinite;}}"
            f"@keyframes kf_cpulse_{i}{{0%,{w1+0.4:.2f}%{{opacity:0;stroke-dashoffset:100;}}"
            f"{w1+1.2:.2f}%{{opacity:0.95;stroke-dashoffset:100;}}51.5%{{opacity:0.95;stroke-dashoffset:-140;}}"
            f"53%,100%{{opacity:0;stroke-dashoffset:-140;}}}}"
        )
    for i in range(2):
        w0 = 29.2 + i * 1.15
        w1 = w0 + 2.3
        c0 = w0 + 0.9
        c1 = c0 + 1.9
        bowtie_css_parts.append(
            f".rw-{i}{{stroke-dasharray:100;animation:kf_rw_{i} {DUR} cubic-bezier(0.22,1,0.36,1) infinite;}}"
            f"@keyframes kf_rw_{i}{{0%,{w0:.2f}%{{stroke-dashoffset:100;opacity:0;}}{w0+0.25:.2f}%{{opacity:1;}}"
            f"{w1:.2f}%,98%{{stroke-dashoffset:0;opacity:1;}}100%{{stroke-dashoffset:100;opacity:0;}}}}"
            f".rcard-{i}{{opacity:0;animation:kf_rcard_{i} {DUR} cubic-bezier(0.22,1,0.36,1) infinite;}}"
            f"@keyframes kf_rcard_{i}{{0%,{c0:.2f}%{{opacity:0;transform:translateX(-16px) scale(0.92);}}"
            f"{c1:.2f}%,98%{{opacity:1;transform:translateX(0) scale(1);}}100%{{opacity:0;}}}}"
            f".rpulse-{i}{{stroke-dasharray:16 84;opacity:0;animation:kf_rpulse_{i} {DUR} linear infinite;}}"
            f"@keyframes kf_rpulse_{i}{{0%,{w1+0.4:.2f}%{{opacity:0;stroke-dashoffset:100;}}"
            f"{w1+1.2:.2f}%{{opacity:0.9;stroke-dashoffset:100;}}52%{{opacity:0.9;stroke-dashoffset:-140;}}"
            f"53.5%,100%{{opacity:0;stroke-dashoffset:-140;}}}}"
        )
    bowtie_css = "\n    ".join(bowtie_css_parts)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="960" height="600" viewBox="0 0 960 600">
  <defs>
    <linearGradient id="bg-win" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0e131b"/>
      <stop offset="100%" stop-color="#090c11"/>
    </linearGradient>

    <linearGradient id="laser-grad" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#38bdf8" stop-opacity="0"/>
      <stop offset="72%" stop-color="#38bdf8" stop-opacity="0.24"/>
      <stop offset="95%" stop-color="#79c0ff" stop-opacity="0.88"/>
      <stop offset="100%" stop-color="#ffffff" stop-opacity="1"/>
    </linearGradient>

    <radialGradient id="glow-red" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#f85149" stop-opacity="0.14"/>
      <stop offset="100%" stop-color="#f85149" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="glow-emerald" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#3fb950" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#3fb950" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="glow-amber" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#d29922" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#d29922" stop-opacity="0"/>
    </radialGradient>

    <pattern id="dot-grid" width="22" height="22" patternUnits="userSpaceOnUse">
      <circle cx="2" cy="2" r="1.05" fill="#1d2635"/>
    </pattern>

    <clipPath id="vp-left">
      <rect x="17" y="133" width="538" height="378" rx="6"/>
    </clipPath>
    <clipPath id="vp-right-code">
      <rect x="578" y="274" width="356" height="140" rx="6"/>
    </clipPath>
  </defs>

  <style><![CDATA[
    .mono {{
      font-family: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace;
    }}
    .sans {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Helvetica, Arial, sans-serif;
    }}

    /* === CAMERA RIG 1 (Step 1: Raw 306F -> Subtle Push-in -> 2.55x Dive into ApplyDamage) === */
    .cam-1 {{
      animation: kf_cam1 {DUR} cubic-bezier(0.22, 1, 0.36, 1) infinite;
    }}
    @keyframes kf_cam1 {{
      0%     {{ opacity: 0; transform: translate(0px, 0px) scale(1.05); }}
      1.8%   {{ opacity: 1; transform: translate(0px, 0px) scale(1.0); }}
      11.5%  {{ opacity: 1; transform: translate(0px, 0px) scale(1.0); }}
      16.0%  {{ opacity: 1; transform: translate(-4px, 0px) scale(1.025); }}
      24.2%  {{ opacity: 1; transform: translate(-4px, 0px) scale(1.025); }}
      28.8%  {{ opacity: 0; transform: translate(-372px, 171px) scale(2.55); }}
      97.5%  {{ opacity: 0; transform: translate(0px, 0px) scale(1.05); }}
      100%   {{ opacity: 0; transform: translate(0px, 0px) scale(1.05); }}
    }}

    /* === CAMERA RIG 2-3 (Step 2 Bowtie -> Step 3 Atomic Pulse -> Step 4 Dim Behind Summary) === */
    .cam-23 {{
      opacity: 0;
      animation: kf_cam23 {DUR} cubic-bezier(0.22, 1, 0.36, 1) infinite;
    }}
    @keyframes kf_cam23 {{
      0%, 25.4% {{ opacity: 0; transform: translate(0px, 14px) scale(0.58); }}
      29.4%     {{ opacity: 1; transform: translate(0px, 0px) scale(1.0); }}
      51.5%     {{ opacity: 1; transform: translate(0px, 0px) scale(1.0); }}
      53.6%     {{ opacity: 1; transform: translate(0px, -3px) scale(1.032); }}
      56.2%     {{ opacity: 1; transform: translate(0px, 0px) scale(1.0); }}
      74.8%     {{ opacity: 1; transform: translate(0px, 0px) scale(1.0); }}
      77.8%     {{ opacity: 0.16; transform: translate(0px, -8px) scale(0.93); }}
      96.5%     {{ opacity: 0.16; transform: translate(0px, -8px) scale(0.93); }}
      99.5%, 100% {{ opacity: 0; transform: translate(0px, 0px) scale(0.88); }}
    }}

    /* === STEP 1 RAW vs PRUNED LAYERS (NON-OVERLAPPING AT LASER SWEEP!) === */
    .s1-raw {{ animation: kf_s1raw {DUR} ease-out infinite; }}
    @keyframes kf_s1raw {{
      0%, 10.8% {{ opacity: 1; }}
      11.8%, 98.2% {{ opacity: 0; }}
      100% {{ opacity: 1; }}
    }}
    .s1-pruned {{ opacity: 0; animation: kf_s1pr {DUR} ease-out infinite; }}
    @keyframes kf_s1pr {{
      0%, 12.0% {{ opacity: 0; }}
      13.2%, 28.8% {{ opacity: 1; }}
      30.2%, 100% {{ opacity: 0; }}
    }}
    .s1-pruned-hud {{ opacity: 0; animation: kf_s1prh {DUR} ease-out infinite; }}
    @keyframes kf_s1prh {{
      0%, 12.0% {{ opacity: 0; }}
      13.2%, 24.6% {{ opacity: 1; }}
      25.6%, 100% {{ opacity: 0; }}
    }}
    .s2-only-tag {{ animation: kf_s2tag {DUR} ease-out infinite; }}
    @keyframes kf_s2tag {{
      0%, 51.8% {{ opacity: 1; }}
      52.6%, 98.5% {{ opacity: 0; }}
      100% {{ opacity: 1; }}
    }}

    /* === LASER SCAN SWEEP (Step 1) === */
    .laser-beam {{ opacity: 0; animation: kf_laser {DUR} cubic-bezier(0.4, 0, 0.2, 1) infinite; }}
    @keyframes kf_laser {{
      0%, 9.6% {{ opacity: 0; transform: translateX(-60px); }}
      10.4%    {{ opacity: 1; transform: translateX(-18px); }}
      14.4%    {{ opacity: 1; transform: translateX(545px); }}
      15.4%, 100% {{ opacity: 0; transform: translateX(570px); }}
    }}

    .w-target-raw {{ stroke-dasharray: 100; animation: kf_wtr {DUR} ease-out infinite; }}
    @keyframes kf_wtr {{
      0%, 0.8% {{ stroke-dashoffset: 100; }}
      3.5%, 100% {{ stroke-dashoffset: 0; }}
    }}

    {noise_css}

    .s1-fold-top {{ opacity: 0; animation: kf_ft {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_ft {{
      0%, 12.6% {{ opacity: 0; transform: translateY(-14px) scale(0.95); }}
      15.4%, 28.8% {{ opacity: 1; transform: translateY(0) scale(1); }}
      30.5%, 100% {{ opacity: 0; }}
    }}
    .s1-fold-bot {{ opacity: 0; animation: kf_fb {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_fb {{
      0%, 13.0% {{ opacity: 0; transform: translateY(14px) scale(0.95); }}
      15.8%, 28.8% {{ opacity: 1; transform: translateY(0) scale(1); }}
      30.5%, 100% {{ opacity: 0; }}
    }}

    .hot-wire-0 {{ stroke-dasharray: 100; opacity: 0; animation: kf_hw0 {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_hw0 {{
      0%, 13.4% {{ stroke-dashoffset: 100; opacity: 0; }}
      13.7% {{ opacity: 1; }}
      16.2%, 28.8% {{ stroke-dashoffset: 0; opacity: 1; }}
      30.5%, 100% {{ opacity: 0; }}
    }}
    .hot-pulse-0 {{ stroke-dasharray: 18 82; opacity: 0; animation: kf_hp0 {DUR} linear infinite; }}
    @keyframes kf_hp0 {{
      0%, 16.4% {{ opacity: 0; stroke-dashoffset: 100; }}
      17.2% {{ opacity: 1; stroke-dashoffset: 100; }}
      24.2% {{ opacity: 1; stroke-dashoffset: -100; }}
      25.5%, 100% {{ opacity: 0; }}
    }}
    .hot-card-0 {{ opacity: 0; animation: kf_hc0 {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_hc0 {{
      0%, 14.3% {{ opacity: 0; transform: translateX(-14px) scale(0.93); }}
      16.9%, 28.8% {{ opacity: 1; transform: translateX(0) scale(1); }}
      30.5%, 100% {{ opacity: 0; }}
    }}

    .hot-wire-1 {{ stroke-dasharray: 100; opacity: 0; animation: kf_hw1 {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_hw1 {{
      0%, 14.5% {{ stroke-dashoffset: 100; opacity: 0; }}
      14.8% {{ opacity: 1; }}
      17.3%, 28.8% {{ stroke-dashoffset: 0; opacity: 1; }}
      30.5%, 100% {{ opacity: 0; }}
    }}
    .hot-card-1 {{ opacity: 0; animation: kf_hc1 {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_hc1 {{
      0%, 15.4% {{ opacity: 0; transform: translateX(-14px) scale(0.93); }}
      18.0%, 28.8% {{ opacity: 1; transform: translateX(0) scale(1); }}
      30.5%, 100% {{ opacity: 0; }}
    }}

    .hot-wire-2 {{ stroke-dasharray: 100; opacity: 0; animation: kf_hw2 {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_hw2 {{
      0%, 15.6% {{ stroke-dashoffset: 100; opacity: 0; }}
      15.9% {{ opacity: 1; }}
      18.4%, 28.8% {{ stroke-dashoffset: 0; opacity: 1; }}
      30.5%, 100% {{ opacity: 0; }}
    }}
    .hot-card-2 {{ opacity: 0; animation: kf_hc2 {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_hc2 {{
      0%, 16.5% {{ opacity: 0; transform: translateX(-14px) scale(0.93); }}
      19.0%, 28.8% {{ opacity: 1; transform: translateX(0) scale(1); }}
      30.5%, 100% {{ opacity: 0; }}
    }}

    .radar-ring {{ transform-box: fill-box; transform-origin: center; animation: kf_radar 1.8s ease-out infinite; }}
    @keyframes kf_radar {{
      0% {{ transform: scale(1); opacity: 0.9; }}
      100% {{ transform: scale(3.0); opacity: 0; }}
    }}

    .reticle-lock {{ opacity: 0; animation: kf_ret {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_ret {{
      0%, 21.8% {{ opacity: 0; transform: scale(1.22); }}
      23.8%, 27.6% {{ opacity: 1; transform: scale(1.0); }}
      29.2%, 100% {{ opacity: 0; transform: scale(0.96); }}
    }}

    /* === STEP 2 BOWTIE & ROLE LABELS === */
    {bowtie_css}

    .bowtie-labels {{ opacity: 0; animation: kf_blab {DUR} ease-out infinite; }}
    @keyframes kf_blab {{
      0%, 29.0% {{ opacity: 0; }}
      31.5%, 98% {{ opacity: 1; }}
      100% {{ opacity: 0; }}
    }}
    .s2-glow {{ animation: kf_s2g {DUR} ease-in-out infinite; }}
    @keyframes kf_s2g {{
      0%, 26% {{ opacity: 0; }}
      30%, 51.5% {{ opacity: 0.9; }}
      54.5%, 100% {{ opacity: 0; }}
    }}
    .mem-card {{ opacity: 0; animation: kf_mem {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_mem {{
      0%, 32.0% {{ opacity: 0; transform: translateY(-12px) scale(0.94); }}
      35.2%, 98% {{ opacity: 1; transform: translateY(0) scale(1); }}
      100% {{ opacity: 0; }}
    }}
    .s2-hint-card {{ opacity: 0; animation: kf_s2h {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_s2h {{
      0%, 34.0% {{ opacity: 0; transform: translateY(14px); }}
      37.0%, 50.8% {{ opacity: 1; transform: translateY(0); }}
      52.6%, 100% {{ opacity: 0; transform: translateY(10px); }}
    }}

    /* === STEP 3 IN-PLACE PATCH + PYTEST WAVE === */
    .s3-ok {{ opacity: 0; animation: kf_s3ok {DUR} ease-out infinite; }}
    @keyframes kf_s3ok {{
      0%, 52.8% {{ opacity: 0; }}
      55.6%, 98% {{ opacity: 1; }}
      100% {{ opacity: 0; }}
    }}
    .s3-ok-pop {{ opacity: 0; animation: kf_s3pop {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_s3pop {{
      0%, 52.8% {{ opacity: 0; transform: scale(0.95); }}
      54.8% {{ opacity: 1; transform: scale(1.03); }}
      57.0%, 98% {{ opacity: 1; transform: scale(1.0); }}
      100% {{ opacity: 0; }}
    }}
    .s3-shockwave {{ opacity: 0; animation: kf_shock {DUR} cubic-bezier(0.16,1,0.3,1) infinite; }}
    @keyframes kf_shock {{
      0%, 52.8% {{ opacity: 0; transform: scale(0.6); }}
      53.8% {{ opacity: 0.85; transform: scale(0.85); }}
      60.5%, 100% {{ opacity: 0; transform: scale(2.4); }}
    }}
    .s3-pulse {{ stroke-dasharray: 20 80; opacity: 0; animation: kf_s3p {DUR} linear infinite; }}
    @keyframes kf_s3p {{
      0%, 53.8% {{ opacity: 0; stroke-dashoffset: 100; }}
      55.0% {{ opacity: 1; stroke-dashoffset: 100; }}
      74.5% {{ opacity: 1; stroke-dashoffset: -140; }}
      76%, 100% {{ opacity: 0; }}
    }}
    .s3-patch-card {{ opacity: 0; animation: kf_s3pc {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_s3pc {{
      0%, 54.0% {{ opacity: 0; transform: translateY(20px) scale(0.96); }}
      57.4%, 74.8% {{ opacity: 1; transform: translateY(0) scale(1); }}
      77.5%, 100% {{ opacity: 0; transform: translateY(10px) scale(0.96); }}
    }}

    /* === STEP 4 FINAL SUMMARY & 3-PART ROLE BREAKDOWN === */
    .s4-overlay {{ opacity: 0; animation: kf_s4ov {DUR} cubic-bezier(0.22,1,0.36,1) infinite; }}
    @keyframes kf_s4ov {{
      0%, 75.8% {{ opacity: 0; transform: translateY(18px) scale(0.96); }}
      79.2%, 96.5% {{ opacity: 1; transform: translateY(0) scale(1); }}
      99.5%, 100% {{ opacity: 0; transform: translateY(-8px) scale(0.97); }}
    }}

    /* === LIVE ARCHITECTURE ROUTER HIGHLIGHTS (RIGHT PANEL TOP) === */
    .rt-cm-chip {{ animation: kf_rtcm {DUR} ease-in-out infinite; }}
    @keyframes kf_rtcm {{
      0%, 9.5%     {{ fill: #121720; stroke: #30363d; }}
      11.0%, 25.5% {{ fill: #102a3c; stroke: #38bdf8; }}
      26.5%, 51.5% {{ fill: #281f0f; stroke: #f2cc60; }}
      53.0%, 75.5% {{ fill: #11161e; stroke: #262c36; }}
      77.0%, 96.5% {{ fill: #102438; stroke: #58a6ff; }}
      100%         {{ fill: #121720; stroke: #30363d; }}
    }}
    .rt-py-chip {{ animation: kf_rtpy {DUR} ease-in-out infinite; }}
    @keyframes kf_rtpy {{
      0%, 51.8%    {{ fill: #11161e; stroke: #262c36; }}
      53.2%, 75.5% {{ fill: #0f2b1e; stroke: #56d364; }}
      77.0%, 96.5% {{ fill: #0f2419; stroke: #3fb950; }}
      100%         {{ fill: #11161e; stroke: #262c36; }}
    }}
    .rt-pulse-cm {{ stroke-dasharray: 24 76; opacity: 0; animation: kf_rpcm {DUR} linear infinite; }}
    @keyframes kf_rpcm {{
      0%, 10.0% {{ opacity: 0; stroke-dashoffset: 100; }}
      11.0%     {{ opacity: 1; stroke-dashoffset: 100; }}
      51.5%     {{ opacity: 1; stroke-dashoffset: -300; }}
      52.5%, 100% {{ opacity: 0; stroke-dashoffset: -300; }}
    }}
    .rt-pulse-py {{ stroke-dasharray: 24 76; opacity: 0; animation: kf_rppy {DUR} linear infinite; }}
    @keyframes kf_rppy {{
      0%, 52.0% {{ opacity: 0; stroke-dashoffset: 100; }}
      53.2%     {{ opacity: 1; stroke-dashoffset: 100; }}
      75.5%     {{ opacity: 1; stroke-dashoffset: -160; }}
      76.8%, 100% {{ opacity: 0; stroke-dashoffset: -160; }}
    }}

    /* === TOP STEPPER SLIDING GLASS PILL === */
    .step-slider {{ animation: kf_slider {DUR} cubic-bezier(0.22, 1, 0.36, 1) infinite; }}
    @keyframes kf_slider {{
      0%, 24.5%    {{ transform: translateX(0px);   fill: #102838; stroke: #38bdf8; }}
      26.8%, 50.5% {{ transform: translateX(132px); fill: #281e0f; stroke: #d29922; }}
      52.8%, 74.5% {{ transform: translateX(264px); fill: #0f2b1e; stroke: #3fb950; }}
      76.8%, 96.8% {{ transform: translateX(396px); fill: #0f2f21; stroke: #56d364; }}
      100%         {{ transform: translateX(0px);   fill: #102838; stroke: #38bdf8; }}
    }}

    /* === TOP PROGRESS BAR === */
    .prog-bar {{ animation: kf_prog {DUR} linear infinite; }}
    @keyframes kf_prog {{
      0%    {{ transform: scaleX(0);    fill: #f85149; }}
      10%   {{ transform: scaleX(0.10); fill: #f85149; }}
      12%   {{ transform: scaleX(0.12); fill: #38bdf8; }}
      26%   {{ transform: scaleX(0.26); fill: #3fb950; }}
      28%   {{ transform: scaleX(0.28); fill: #d29922; }}
      52%   {{ transform: scaleX(0.52); fill: #d29922; }}
      54%   {{ transform: scaleX(0.54); fill: #56d364; }}
      100%  {{ transform: scaleX(1.0);  fill: #56d364; }}
    }}

    /* === NON-OVERLAPPING STAGE TRANSITIONS (ZERO GHOST TEXT OVERLAP!) === */
    .st1 {{ animation: kf_st1 {DUR} ease-out infinite; }}
    .st2 {{ opacity: 0; animation: kf_st2 {DUR} ease-out infinite; }}
    .st3 {{ opacity: 0; animation: kf_st3 {DUR} ease-out infinite; }}
    .st4 {{ opacity: 0; animation: kf_st4 {DUR} ease-out infinite; }}
    @keyframes kf_st1 {{
      0%, 24.6% {{ opacity: 1; }}
      25.6%, 98.4% {{ opacity: 0; }}
      100% {{ opacity: 1; }}
    }}
    @keyframes kf_st2 {{
      0%, 25.8% {{ opacity: 0; }}
      26.8%, 50.6% {{ opacity: 1; }}
      51.6%, 100% {{ opacity: 0; }}
    }}
    @keyframes kf_st3 {{
      0%, 51.8% {{ opacity: 0; }}
      52.8%, 74.6% {{ opacity: 1; }}
      75.6%, 100% {{ opacity: 0; }}
    }}
    @keyframes kf_st4 {{
      0%, 75.8% {{ opacity: 0; }}
      76.8%, 97.2% {{ opacity: 1; }}
      98.2%, 100% {{ opacity: 0; }}
    }}

    /* === LIVE ANIMATED TELEMETRY METERS === */
    .quota-fill {{ animation: kf_quota {DUR} cubic-bezier(0.22, 1, 0.36, 1) infinite; }}
    @keyframes kf_quota {{
      0%     {{ transform: scaleX(0.20); fill: #f85149; }}
      7.5%   {{ transform: scaleX(0.92); fill: #f85149; }}
      11.0%  {{ transform: scaleX(0.92); fill: #f85149; }}
      15.5%  {{ transform: scaleX(0.22); fill: #38bdf8; }}
      26.0%  {{ transform: scaleX(0.22); fill: #38bdf8; }}
      31.5%  {{ transform: scaleX(0.40); fill: #d29922; }}
      51.5%  {{ transform: scaleX(0.40); fill: #d29922; }}
      56.5%  {{ transform: scaleX(0.53); fill: #3fb950; }}
      96.5%  {{ transform: scaleX(0.53); fill: #3fb950; }}
      100%   {{ transform: scaleX(0.20); fill: #f85149; }}
    }}
    .cap-fill {{ animation: kf_cap {DUR} cubic-bezier(0.22, 1, 0.36, 1) infinite; }}
    @keyframes kf_cap {{
      0%     {{ transform: scaleX(0.35); fill: #f85149; }}
      7.5%   {{ transform: scaleX(1.00); fill: #f85149; }}
      11.0%  {{ transform: scaleX(1.00); fill: #f85149; }}
      15.5%  {{ transform: scaleX(0.97); fill: #38bdf8; }}
      26.0%  {{ transform: scaleX(0.97); fill: #38bdf8; }}
      31.5%  {{ transform: scaleX(0.36); fill: #d29922; }}
      51.5%  {{ transform: scaleX(0.36); fill: #d29922; }}
      56.5%  {{ transform: scaleX(0.21); fill: #3fb950; }}
      96.5%  {{ transform: scaleX(0.21); fill: #3fb950; }}
      100%   {{ transform: scaleX(0.35); fill: #f85149; }}
    }}

    /* === STAGGERED STREAMING CODE LINES === */
    {stagger_css}

    @media (prefers-reduced-motion: reduce) {{
      * {{ animation: none !important; }}
      .st1, .st2, .st3, .cam-1, .s1-raw, .s1-pruned, .s1-pruned-hud, .laser-beam,
      .s2-only-tag, .s2-hint-card, .s3-patch-card,
      .c0-0, .c0-1, .c0-2, .c0-3, .c0-4, .c0-5,
      .c1-0, .c1-1, .c1-2, .c1-3, .c1-4, .c1-5,
      .c2-0, .c2-1, .c2-2, .c2-3, .c2-4, .c2-5,
      .c3-0, .c3-1, .c3-2, .c3-3, .c3-4, .c3-5 {{ opacity: 0 !important; }}
      .st4, .s4-overlay, .c4-0, .c4-1, .c4-2, .c4-3, .c4-4, .c4-5 {{
        opacity: 1 !important;
        transform: none !important;
      }}
      .cam-23 {{ opacity: 0.16 !important; transform: translate(0px, -8px) scale(0.93) !important; }}
      .step-slider {{ transform: translateX(396px) !important; fill: #0f2f21 !important; stroke: #56d364 !important; }}
      .prog-bar {{ transform: scaleX(1) !important; fill: #56d364 !important; }}
      .quota-fill {{ transform: scaleX(0.53) !important; fill: #3fb950 !important; }}
      .cap-fill {{ transform: scaleX(0.21) !important; fill: #3fb950 !important; }}
    }}
  ]]></style>

  <!-- Outer IDE Window Shell -->
  <rect x="0.5" y="0.5" width="959" height="599" rx="12" fill="url(#bg-win)" stroke="#30363d"/>

  <!-- Top Chrome Bar -->
  <path d="M 1 12 Q 1 1 12 1 L 948 1 Q 959 1 959 12 L 959 44 L 1 44 Z" fill="#131820"/>
  <line x1="0" y1="44" x2="960" y2="44" stroke="#262c36"/>
  <g transform="translate(0, 42.5)">
    <rect class="prog-bar" x="0" y="0" width="960" height="2.2" fill="#58a6ff"/>
  </g>

  <circle cx="22" cy="22" r="5.5" fill="#ff5f56"/>
  <circle cx="40" cy="22" r="5.5" fill="#ffbd2e"/>
  <circle cx="58" cy="22" r="5.5" fill="#27c93f"/>
  {txt(78, 26, "MemIR-MCP", cls="sans", size=13.5, fill="#f0f6fc", weight="700")}
  {box(170, 12, 48, 20, "#1c2430", "#30363d", rx=10, sw=1.0)}
  {txt(194, 25.5, "v1.5.1", cls="mono", size=9.6, fill="#79c0ff", weight="600", anchor="middle")}
  {txt(229, 26, "Native Rust + Python · 749 tok", cls="sans", size=11.0, fill="#8b949e", weight="500")}

  <!-- 4-Step Segmented Stepper with Sliding Glass Indicator -->
  {box(416, 8, 528, 28, "#0c1017", "#262c36", rx=14, sw=1.1)}
  <rect class="step-slider" x="418" y="10" width="128" height="24" rx="12" fill="#102838" stroke="#38bdf8" stroke-width="1.3"/>
  {txt(482, 25.5, "1. Map Repo", cls="sans", size=10.6, fill="#f0f6fc", weight="600", anchor="middle")}
  {txt(614, 25.5, "2. Trace Impact", cls="sans", size=10.6, fill="#f0f6fc", weight="600", anchor="middle")}
  {txt(746, 25.5, "3. Patch & Test", cls="sans", size=10.6, fill="#f0f6fc", weight="600", anchor="middle")}
  {txt(878, 25.5, "4. AI Reply", cls="sans", size=10.6, fill="#f0f6fc", weight="600", anchor="middle")}

  <!-- ================================================================== -->
  <!-- PERSISTENT USER PROMPT BAR (y=52..94) — THE STARTING TRIGGER       -->
  <!-- ================================================================== -->
  {box(16, 52, 928, 42, "#111722", "#2d3848", rx=9, sw=1.2)}
  {box(26, 62, 68, 22, "#162944", "#388bfd", rx=6, sw=1.0)}
  {txt(60, 76.5, "PROMPT", cls="sans", size=9.5, fill="#79c0ff", weight="800", anchor="middle")}
  {txt(104, 77, '"Fix the boss crit shield overflow bug in ApplyDamage and verify all callers pass tests."', cls="sans", size=12.0, fill="#f0f6fc", weight="600")}

  <!-- Live AI Current Action Badge on Right of Prompt Bar -->
  <g class="st1">
    {box(742, 61, 192, 24, "#102838", "#38bdf8", rx=12, sw=1.1)}
    <circle cx="757" cy="73" r="3.5" fill="#38bdf8"/>
    {txt(768, 77, "AI -> cm_read (Map Repo)", cls="sans", size=10.3, fill="#79c0ff", weight="700")}
  </g>
  <g class="st2">
    {box(742, 61, 192, 24, "#261d0e", "#d29922", rx=12, sw=1.1)}
    <circle cx="757" cy="73" r="3.5" fill="#f2cc60"/>
    {txt(768, 77, "AI -> cm_read (Impact)", cls="sans", size=10.3, fill="#f2cc60", weight="700")}
  </g>
  <g class="st3">
    {box(742, 61, 192, 24, "#0f2b1e", "#3fb950", rx=12, sw=1.1)}
    <circle cx="757" cy="73" r="3.5" fill="#56d364"/>
    {txt(768, 77, "AI -> py_exec (Edit+Test)", cls="sans", size=10.3, fill="#7ee787", weight="700")}
  </g>
  <g class="st4">
    {box(742, 61, 192, 24, "#103020", "#56d364", rx=12, sw=1.2)}
    <circle cx="757" cy="73" r="3.5" fill="#56d364"/>
    {txt(768, 77, "AI -> Done in 2 tool calls!", cls="sans", size=10.3, fill="#7ee787", weight="700")}
  </g>

  <!-- ================================================================== -->
  <!-- LEFT PANEL: VISUAL CODEBASE CANVAS (x=16..556, y=104..512)         -->
  <!-- ================================================================== -->
  {box(16, 104, 540, 408, "#0b0f15", "#242b35", rx=9, sw=1.2)}
  <line x1="16" y1="132" x2="556" y2="132" stroke="#21262d"/>

  <g class="st1">
    <circle cx="30" cy="118" r="3.5" fill="#38bdf8"/>
    {txt(42, 122, "CODEBASE VIEW  ·  MEMIR PRUNES 306 FILES -> 8.59 KB", cls="sans", size=10.2, fill="#79c0ff", weight="700")}
    {txt(542, 122, "0 EXEC · 141ms", cls="mono", size=9.6, fill="#7ee787", weight="600", anchor="end")}
  </g>
  <g class="st2">
    <circle cx="30" cy="118" r="3.5" fill="#f2cc60"/>
    {txt(42, 122, "ZOOMED 2.55×  ·  2-HOP IMPACT GRAPH + MEMIR MEMORY", cls="sans", size=10.2, fill="#f2cc60", weight="700")}
    {txt(542, 122, "4 CALLERS + RULES", cls="mono", size=9.6, fill="#d2a8ff", weight="600", anchor="end")}
  </g>
  <g class="st3">
    <circle cx="30" cy="118" r="3.5" fill="#56d364"/>
    {txt(42, 122, "LIVE CODEBASE  ·  ATOMIC 2-FILE PATCH + PYTEST", cls="sans", size=10.2, fill="#56d364", weight="700")}
    {txt(542, 122, "26/26 PASS · 0.42s", cls="mono", size=9.6, fill="#7ee787", weight="600", anchor="end")}
  </g>
  <g class="st4">
    <circle cx="30" cy="118" r="3.5" fill="#56d364"/>
    {txt(42, 122, "VERIFIED RESULT  ·  WHAT EACH COMPONENT DID", cls="sans", size=10.2, fill="#7ee787", weight="700")}
    {txt(542, 122, "-68% CALLS · -42% TOK", cls="mono", size=9.6, fill="#56d364", weight="600", anchor="end")}
  </g>

  <g clip-path="url(#vp-left)">
    {anchor_wrap(286, 322, "cam-1", world_1_inner)}
    {anchor_wrap(286, 322, "cam-23", world_23_inner)}

    <!-- Cyan MemIR Laser Scan Beam -->
    <g class="laser-beam">
      <rect x="17" y="133" width="54" height="378" fill="url(#laser-grad)"/>
    </g>

    <!-- Step 4 Crisp Summary & 3-Tool Role Legend -->
    {s4_summary_overlay}
  </g>

  <!-- ================================================================== -->
  <!-- RIGHT PANEL: LIVE AI ARCHITECTURE ROUTER + WHAT IT DOES + PAYLOAD  -->
  <!-- ================================================================== -->
  {box(568, 104, 376, 408, "#090c10", "#242b35", rx=9, sw=1.2)}
  <line x1="568" y1="132" x2="944" y2="132" stroke="#21262d"/>
  {txt(582, 122, "INSIDE THE AI AGENT", cls="sans", size=10.3, fill="#8b949e", weight="700")}

  <g class="st1">
    {box(810, 110, 122, 17, "#102838", "#38bdf8", rx=8.5, sw=1.0)}
    {txt(871, 122, "READ-ONLY PHASE", cls="mono", size=8.8, fill="#79c0ff", weight="700", anchor="middle")}
  </g>
  <g class="st2">
    {box(810, 110, 122, 17, "#261d0e", "#d29922", rx=8.5, sw=1.0)}
    {txt(871, 122, "TRACE & MEMORY", cls="mono", size=8.8, fill="#f2cc60", weight="700", anchor="middle")}
  </g>
  <g class="st3">
    {box(810, 110, 122, 17, "#0f2b1e", "#3fb950", rx=8.5, sw=1.0)}
    {txt(871, 122, "EDIT + TEST PHASE", cls="mono", size=8.8, fill="#56d364", weight="700", anchor="middle")}
  </g>
  <g class="st4">
    {box(810, 110, 122, 17, "#0f2f21", "#56d364", rx=8.5, sw=1.0)}
    {txt(871, 122, "COMPLETE (2 CALLS)", cls="mono", size=8.8, fill="#7ee787", weight="700", anchor="middle")}
  </g>

  <!-- 1. LIVE ARCHITECTURE ROUTER (AI Agent -> cm_read / py_exec -> Repo) -->
  {box(578, 139, 356, 70, "#0d121a", "#1f2630", rx=8, sw=1.0)}
  <!-- Wires -->
  {bezier(654, 174, 694, 158, stroke="#2d3848", sw=1.6)}
  {bezier(820, 158, 860, 174, stroke="#2d3848", sw=1.6)}
  {bezier(654, 174, 694, 190, stroke="#2d3848", sw=1.6)}
  {bezier(820, 190, 860, 174, stroke="#2d3848", sw=1.6)}
  <!-- Active glowing signal pulses along wires -->
  {bezier(654, 174, 694, 158, stroke="#38bdf8", sw=2.4, cls="rt-pulse-cm", path_len=True)}
  {bezier(820, 158, 860, 174, stroke="#38bdf8", sw=2.4, cls="rt-pulse-cm", path_len=True)}
  {bezier(654, 174, 694, 190, stroke="#56d364", sw=2.4, cls="rt-pulse-py", path_len=True)}
  {bezier(820, 190, 860, 174, stroke="#56d364", sw=2.4, cls="rt-pulse-py", path_len=True)}

  <!-- AI Agent Node -->
  {box(586, 155, 68, 38, "#161f2e", "#58a6ff", rx=7, sw=1.25)}
  {txt(620, 171, "AI", cls="sans", size=11.0, fill="#ffffff", weight="800", anchor="middle")}
  {txt(620, 185, "Agent", cls="sans", size=9.2, fill="#79c0ff", weight="600", anchor="middle")}

  <!-- Split-Privilege Tool 1: cm_read -->
  {box(694, 145, 126, 26, "#121720", "#30363d", rx=6, sw=1.35, cls="rt-cm-chip")}
  {txt(757, 161.5, "cm_read · read-only", cls="mono", size=9.2, fill="#e6edf3", weight="700", anchor="middle")}

  <!-- Split-Privilege Tool 2: py_exec -->
  {box(694, 177, 126, 26, "#11161e", "#262c36", rx=6, sw=1.35, cls="rt-py-chip")}
  {txt(757, 193.5, "py_exec · edit+test", cls="mono", size=9.2, fill="#e6edf3", weight="700", anchor="middle")}

  <!-- Repo Node -->
  {box(860, 155, 66, 38, "#131a24", "#30363d", rx=7, sw=1.2)}
  {txt(893, 171, "Repo", cls="sans", size=10.8, fill="#e6edf3", weight="700", anchor="middle")}
  {txt(893, 185, "306F", cls="mono", size=9.0, fill="#8b949e", weight="600", anchor="middle")}

  <!-- 2. "WHAT AI DOES NOW" PLAIN-ENGLISH CALLOUT BOX (y=216..266) -->
  <g class="st1">
    {box(578, 216, 356, 50, "#0e1e2c", "#38bdf8", rx=7, sw=1.1)}
    {txt(590, 235, "STEP 1: AI maps 306 files without reading them", cls="sans", size=11.0, fill="#79c0ff", weight="700")}
    {txt(590, 254, "cm_read folds 292 junk files & ranks hot symbols (0 exec).", cls="sans", size=10.1, fill="#c9d1d9", weight="400")}
  </g>
  <g class="st2">
    {box(578, 216, 356, 50, "#231a0d", "#d29922", rx=7, sw=1.1)}
    {txt(590, 235, "STEP 2: AI traces every caller & loads rules", cls="sans", size=11.0, fill="#f2cc60", weight="700")}
    {txt(590, 254, "Gets exact file:line call sites + MemIR !RULE/!BUG context.", cls="sans", size=10.1, fill="#e6edf3", weight="400")}
  </g>
  <g class="st3">
    {box(578, 216, 356, 50, "#0d2419", "#3fb950", rx=7, sw=1.1)}
    {txt(590, 235, "STEP 3: AI patches 2 files & tests in 1 turn", cls="sans", size=11.0, fill="#7ee787", weight="700")}
    {txt(590, 254, "py_exec applies edits atomically, saves undo & runs pytest.", cls="sans", size=10.1, fill="#e6edf3", weight="400")}
  </g>
  <g class="st4">
    {box(578, 216, 356, 50, "#0d271c", "#56d364", rx=7, sw=1.2)}
    {txt(590, 235, "STEP 4: AI replies — 42.1% less quota spent", cls="sans", size=11.0, fill="#56d364", weight="700")}
    {txt(590, 254, "2 tool calls instead of 9 · 0 disk spills · 26/26 tests pass.", cls="sans", size=10.1, fill="#e6edf3", weight="400")}
  </g>

  <!-- 3. COMPACT MCP CALL & RESPONSE STREAM (y=274..414) -->
  {box(578, 274, 356, 138, "#070a0e", "#1e2530", rx=7, sw=1.0)}
  <g clip-path="url(#vp-right-code)">
    <g>{build_code_lines("c0", 588, 294, raw_code_lines)}</g>
    <g>{build_code_lines("c1", 588, 294, c1_lines)}</g>
    <g>{build_code_lines("c2", 588, 294, c2_lines)}</g>
    <g>{build_code_lines("c3", 588, 294, c3_lines)}</g>
    <g>{build_code_lines("c4", 588, 294, c4_lines)}</g>
  </g>

  <!-- 4. PERSISTENT LIVE TELEMETRY BARS (y=420..502) -->
  {box(578, 420, 356, 82, "#0d1219", "#21262d", rx=8, sw=1.0)}

  <!-- Quota Bar -->
  {txt(590, 437, "BILLABLE QUOTA (vs 74.2k baseline)", cls="sans", size=9.2, fill="#8b949e", weight="700")}
  <g class="s1-raw">{txt(922, 437, "74.2k tok · 9 calls", cls="mono", size=9.3, fill="#ffa198", weight="700", anchor="end")}</g>
  <g class="s1-pruned-hud">{txt(922, 437, "14.8k tok · 1 call", cls="mono", size=9.3, fill="#79c0ff", weight="700", anchor="end")}</g>
  <g class="st2">{txt(922, 437, "28.4k tok · 1 call", cls="mono", size=9.3, fill="#f2cc60", weight="700", anchor="end")}</g>
  <g class="st3">{txt(922, 437, "42.9k tok (-42.1%)", cls="mono", size=9.3, fill="#56d364", weight="700", anchor="end")}</g>
  <g class="st4">{txt(922, 437, "42.9k tok (-42.1%)", cls="mono", size=9.3, fill="#56d364", weight="700", anchor="end")}</g>
  {box(590, 444, 332, 8.5, "#161c26", "#262c36", rx=4.2, sw=0.8)}
  <g transform="translate(590, 444)">
    <rect class="quota-fill" x="0" y="0" width="332" height="8.5" rx="4.2" fill="#f85149"/>
  </g>
  <line x1="895" y1="441" x2="895" y2="455" stroke="#f85149" stroke-width="1.3" stroke-dasharray="2,2" opacity="0.75"/>

  <!-- Payload Cap Bar -->
  {txt(590, 474, "PAYLOAD CAP (<= 8.8 KB · ZERO SPILLS)", cls="sans", size=9.2, fill="#8b949e", weight="700")}
  <g class="s1-raw">{txt(922, 474, "OVERFLOW · disk spill!", cls="mono", size=9.3, fill="#f85149", weight="700", anchor="end")}</g>
  <g class="s1-pruned-hud">{txt(922, 474, "8.59 KB · 0 spills", cls="mono", size=9.3, fill="#79c0ff", weight="700", anchor="end")}</g>
  <g class="st2">{txt(922, 474, "3.18 KB · 0 spills", cls="mono", size=9.3, fill="#f2cc60", weight="700", anchor="end")}</g>
  <g class="st3">{txt(922, 474, "1.84 KB · 0 spills", cls="mono", size=9.3, fill="#56d364", weight="700", anchor="end")}</g>
  <g class="st4">{txt(922, 474, "1.84 KB · 0 spills", cls="mono", size=9.3, fill="#56d364", weight="700", anchor="end")}</g>
  {box(590, 481, 332, 8.5, "#161c26", "#262c36", rx=4.2, sw=0.8)}
  <g transform="translate(590, 481)">
    <rect class="cap-fill" x="0" y="0" width="332" height="8.5" rx="4.2" fill="#f85149"/>
  </g>

  <!-- ================================================================== -->
  <!-- FULL-WIDTH PLAIN-ENGLISH STORY CAPTION STRIP (y=522..558)          -->
  <!-- ================================================================== -->
  <g class="st1">
    {box(16, 522, 928, 36, "#0e1d2b", "#38bdf8", rx=8, sw=1.2)}
    <circle cx="34" cy="540" r="4" fill="#38bdf8"/>
    {txt(48, 544, "1. AFTER YOUR PROMPT: AI calls read-only cm_read(op=\"map\") — MemIR folds 292 junk files & pinpoints hot symbol ApplyDamage in 141ms.", cls="sans", size=11.1, fill="#a5d6ff", weight="600")}
  </g>
  <g class="st2">
    {box(16, 522, 928, 36, "#221a0d", "#d29922", rx=8, sw=1.2)}
    <circle cx="34" cy="540" r="4" fill="#f2cc60"/>
    {txt(48, 544, "2. DEEP DIVE: AI zooms into ApplyDamage via cm_read(impact:) — mapping 2-hop callers, callees, and saved !RULE / !BUG memory.", cls="sans", size=11.1, fill="#f2cc60", weight="600")}
  </g>
  <g class="st3">
    {box(16, 522, 928, 36, "#0d251b", "#3fb950", rx=8, sw=1.2)}
    <circle cx="34" cy="540" r="4" fill="#56d364"/>
    {txt(48, 544, "3. ATOMIC FIX + CHECKPOINT: AI invokes py_exec once to patch 2 files, pass 26/26 tests, and save .memir/checkpoint.ir for /compact.", cls="sans", size=11.1, fill="#7ee787", weight="600")}
  </g>
  <g class="st4">
    {box(16, 522, 928, 36, "#0e291d", "#56d364", rx=8, sw=1.3)}
    <circle cx="34" cy="540" r="4" fill="#56d364"/>
    {txt(48, 544, "4. DONE: AI replies with verified fix in 2 tool calls instead of 9 (-68% calls · -42.1% token quota · 0 disk spills · 0 external dependencies).", cls="sans", size=11.1, fill="#7ee787", weight="700")}
  </g>

  <!-- Bottom Chrome Footer -->
  <path d="M 1 566 L 959 566 L 959 588 Q 959 599 948 599 L 12 599 Q 1 599 1 588 Z" fill="#131820"/>
  <line x1="0" y1="566" x2="960" y2="566" stroke="#262c36"/>
  {txt(20, 587, "github.com/memir-dev/MemIR-MCP · 0 Deps (Python 3.8+ stdlib) · 749 resident tok", cls="mono", size=10.2, fill="#8b949e")}
  {txt(940, 587, "Claude Code · Cursor · Codex · Antigravity · +6", cls="sans", size=10.5, fill="#58a6ff", weight="600", anchor="end")}
</svg>
"""


if __name__ == "__main__":
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    svg_data = build_svg()
    OUT_PATH.write_text(svg_data, encoding="utf-8", newline="\n")
    print(f"[OK] Wrote {OUT_PATH} ({len(svg_data):,} bytes)")
