# Frugal: UI

For any task that builds or restyles a UI (page, site, app screen, dashboard, prototype, design). Aesthetics come from the brief and frontend-design if installed; this module adds completeness. Project UI rules (a design system, a ui skill, approved previews) win.

- The design is the whole kit, not only the page: the components the screens use plus the standard set they need. Button variants (primary, secondary/ghost, danger, icon), text input, textarea, select/dropdown, checkbox, radio, switch, tooltip, menu/popover, modal dialog, toast, tabs, list/table rows, scrollbars, focus ring, text selection. These are part of the requested design, never "unrequested extras": build only the ones the UI uses, but every one it uses is fully styled.
- Every interactive element is a real `button`, `a` or native control with hover, `:active`, `:focus-visible`, `:disabled` (and busy, selected, open where they apply). One token system drives all of them.
- Native first, styled with the tokens down to its parts:
  - Scrollbars on every scroll container, the page included: `scrollbar-color`, `scrollbar-width`, plus `::-webkit-scrollbar` for older engines. Also `color-scheme`, `accent-color` (checkbox, radio, range), `::selection`.
  - `<dialog>` opened with `showModal()`, styled `::backdrop`, Escape closes, focus returns to the opener.
  - Menus and popovers use the `popover` attribute.
  - Tooltips are a styled element tied with `aria-describedby`, shown on keyboard focus too; never the native `title` alone.
  - `<select>`: `appearance: base-select` where supported with a styled closed state as fallback, or a custom listbox (ARIA listbox pattern) when the open list must match the design.
- Every panel that loads data has loading, empty (says what to do next) and error (message plus retry) states.
- A design or prototype deliverable shows the kit: a components section or page with each component in each state (light and dark if both exist).
- Done check: view each component in each state (screenshot if the environment allows); grep the output for unstyled native controls, `title=` tooltips and missing scrollbar rules.
