# Design drawings

| File | What |
| --- | --- |
| [room-dimensions.html](room-dimensions.html) | Dimensional drawing of the crew room layout (UI-ROOM-001, rev C, light theme): every spacing, size, radius and offset as a code, with its variable in `styles.css` |
| [room-dimensions-motion.html](room-dimensions-motion.html) | The same sheet as a ~10 s film; `?t=4.5` freezes a frame |
| [room-dimensions-motion.mp4](room-dimensions-motion.mp4) | Rendered film, 1920×1080, 30 fps |

The layout tokens at the top of `src/devops_agent_lambdas/crew/web/styles.css` (`--s1`, `--s2`, `--s3`,
`--control-h`, `--card-h`, `--avatar`, `--hud-h`) are the codes on the sheet. Change a token and the
drawing's table together.

After changing the drawing, rebuild the film (HTML), then render the video (mp4):

```bash
python3 docs/design/build_motion.py
```

```bash
docs/design/render_motion.sh
```

The drawings open from disk in any browser; the film needs JavaScript.

## Crew room design system

Everything lives at the top of `styles.css`; components below it use only these tokens. The look is a warm
light theme for everyday people: soft shapes, gentle depth, plain words. The orange block creature (pixel
art, crisp edges) is the one pixel thing left.

**Logo:** `web/icons/logo.svg`. A cream C (the room) with one orange square (the agent) on dark brown. Flat, and only
colours of the app: `--night`, `--agent`, `--bone`.

| Group | Tokens | Rule |
| --- | --- | --- |
| Type | `--t-xs` 12, `--t-sm` 13, `--t-md` 15, `--t-lg` 17, `--t-xl` 20, `--t-2xl` 24, `--t-3xl` 32 | Inter for all text; Silkscreen only for the logo and the start-screen title |
| Space | `--sp-1` to `--sp-7` (4, 8, 12, 16, 24, 32, 48) | A 4px grid; the drawing's `--s1`, `--s2`, `--s3` stay as the layout edges |
| Colour | `--night` page, `--night-2` cards, `--night-3` raised, `--stone*` lines, `--bone` / `--dim` / `--cloud` text, `--agent*` orange, `--go*` green, `--warn*`, `--bad*` | Text is at least 4.5:1 on every surface (`--agent-text` for orange text, `--cloud` is 5.9:1 on white) |
| Shape | `--r-sm` 8, `--r-md` 12, `--r-lg` 20, `--r-pill` 99; `--shadow-1`, `--shadow-2` | Two soft shadow layers, no hard edges |
| Motion | `--ease`, `--spring`, `--dur-1` 140 ms, `--dur-2` 240 ms, `--dur-3` 420 ms | Transform and opacity only; everything stops under `prefers-reduced-motion`; sound is on until the person turns it off (`clicks.js`: one tap or buzz per press) |

States every control has: rest, hover (lifts 1px), `:focus-visible` (3px orange outline), active (presses),
disabled (50%), loading (`.loading`: label kept, a bar slides under it, no layout shift) and error
(`aria-invalid`, `.banner.bad`, `.error-text`). Empty and failed screens use one component (`stateCard` in
`app.js`: faded agent, title, one sentence, one action). Touch devices (`pointer: coarse`) get 44px targets.
Fonts are served by the Lambda from `web/fonts/` (see its README).

## Wording

People see agents, projects, "what it can do", playbooks, Start and Save changes, never repositories, skills or
deploys. Every playbook row says how far it goes with a quiet marker (looks only, suggests changes, fixes
automatically and what the fix does), and the agent's panel warns in plain words when nothing is picked or when
suggestions arrive as text because code fixes are off. The
top bar shows the month's agent hours as hours left (or hours used where AWS sets no limit) with the reset date; each
meter's hover says what the hours pay for. `copy.js` translates server messages into plain sentences, and an error
keeps what AWS or the server said under "Details".
