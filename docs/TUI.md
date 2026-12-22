# Abra’s terminal design language

The transcript is the reading surface. Give the most depth to the thing that takes the next keystroke. A tool finishing, a long answer or a new heading shouldn’t compete with the input for attention.

Milotic’s default styles use nearby tones for a view, a card and a floating surface. Abra translates that relationship into terminal cells. The terminal supplies the canvas. The palette in `src/shades.hydro` mixes it toward a light ink on dark backgrounds and a dark ink on light backgrounds.

| Depth | Role | Where to use it |
| --- | --- | --- |
| 0 | Canvas | Prose, code and the recessed text field. Keep the terminal’s default foreground and background. |
| 1 | Rest | A 5% shift separates submitted prompts, workspace information and model details from the transcript. |
| 2 | Panel | A 10% shift raises the composer around its input and identifies the active tab. |
| 3 | Float | A 15% shift brings a temporary menu or dialog forward. Dim the conversation behind a dialog and suspend its links until dismissal. |

**Focus is a state.** Tint just the selected row with Aqua. Keep a `›` marker visible when color is unavailable. Use bold for headings and emphasis, a quieter tone for paths, hints and descriptions, and status colors for success, warnings and failures.

**Spacing carries structure.** Use two columns of horizontal padding on regular surfaces. Leave a blank line between groups. Let the draft grow from one line, and remove decorative space first when the terminal shrinks. Keep completion rows above the field so browsing doesn’t displace the cursor.

**Terminal support.** Abra asks for the background with OSC 11 on entry. It renders immediately using a Milotic view tone, with `COLORFGBG` as a light-theme hint. A reply updates the shades without changing the draft. Truecolor terminals get RGB shades, 256-color terminals use the neutral ramp and a blue selection, and basic terminals use ANSI colors and reverse video. The terminal palette itself is never modified.
