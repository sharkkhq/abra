# Abra’s terminal design language

The home screen centers a two-tone green block wordmark above the workspace path. In a conversation, a small wordmark takes its place and gives the space back to the transcript.

**Two levels.** Prose, code, workspace information and model details sit directly on the terminal canvas. The composer, submitted prompts, table headers and menus share one surface shade. `src/shades.hydro` mixes the terminal background 7% toward light ink on dark themes or dark ink on light themes.

**Focus.** A green `▍` marks the composer and every line of a submitted user message. Tint the active menu row green and keep a `›` marker so selection remains clear without color. Use bold for headings and emphasis, muted text for paths, hints and descriptions, and reserve amber and red for warnings and failures.

**Dialogs.** Darken the full terminal behind the dialog and suspend background links until dismissal. Keep the search field stationary while the list filters. Align descriptions in a second column when space allows. Green provider headings stay with the first visible model in each group and do not take keyboard focus.

**Spacing carries structure.** Use two columns of horizontal padding on regular surfaces. Leave a blank line between groups. Let the draft grow from one line, and remove decorative space first when the terminal shrinks. Keep completion rows above the field so browsing doesn’t displace the cursor.

**Tools.** Keep consecutive tool results in a single disclosure row. Use `▸` for the summary and `▾` for the expanded list. Preserve the user’s draft, the position of the heading and the open or closed state of other groups when toggling a row. A new assistant message ends the group.

**Live activity.** Use the existing busy row. Pulse the count and label in blue for subagents and yellow for shells. Hide zero counts and keep text positions stable. Ctrl+G or a counter click opens a nonblocking dialog; keep reading process pipes while it is open. Highlight the selected job, align elapsed times on the right and follow its output until the user scrolls up. Esc returns to the chat without interrupting work.

**Terminal support.** Abra asks for the background with OSC 11 on entry. It renders immediately using a Milotic view tone, with `COLORFGBG` as a light-theme hint. A reply updates the shades without changing the draft. Truecolor terminals get RGB shades, 256-color terminals use a neutral ramp and green accents, and basic terminals use ANSI colors and reverse video. The terminal palette itself is never modified.
