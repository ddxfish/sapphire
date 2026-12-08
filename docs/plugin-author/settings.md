# Settings

Plugins can declare settings that render automatically in the web UI — no JavaScript needed. For complex interactive UIs, a custom web module is also supported.

## Manifest-Declared Settings

Declare settings in `plugin.json` and they auto-render in Settings > Plugins:

```json
"capabilities": {
  "settings": [
    {"key": "api_key", "type": "string", "label": "API Key", "default": "", "widget": "password", "help": "Your API key"},
    {"key": "units", "type": "string", "label": "Units", "default": "metric", "options": [{"label": "Metric", "value": "metric"}, {"label": "Imperial", "value": "imperial"}]},
    {"key": "cache_min", "type": "number", "label": "Cache (min)", "default": 15},
    {"key": "enabled", "type": "boolean", "label": "Enabled", "default": true}
  ]
}
```

### Field Schema

| Field | Required | Description |
|-------|----------|-------------|
| `key` | yes | Setting key (unique within plugin) |
| `type` | yes | `"string"`, `"number"`, `"boolean"`, `"list"` (array of strings), `"rows"` (array of objects), `"found"` (live pick list) |
| `label` | yes | Display name |
| `default` | yes | Default value |
| `help` | no | Description text |
| `widget` | no | Override: `"textarea"`, `"password"`, `"select"`, `"radio"`, `"button"` (action button), `"rows"` (a list of objects, needs `columns`), `"found"`, `"list"` |
| `options` | no | `[{label, value}]` for select/radio |
| `placeholder` | no | Input hint text |
| `min` / `max` | no | Bounds for a number field |
| `rows` | no | Textarea height in lines (default 8; 4 for a secret textarea) |
| `secret` | no | Textarea only: never echoed back — shows "Set" + clear, like `password` (for pasted multi-line keys) |
| `hidden` | no | `true` = never rendered on the Plugins page and skipped on save there (for a field your own UI owns) |
| `confirm` | no | Danger confirm gate (see below) |
| `show_if` | no | `{"other_key": "value"}` - the field shows only while that other field has that value. Hidden fields still save |
| `columns` | rows only | Column keys, or `{key, label, placeholder}` objects. `add_label` names the add button |
| `button_label`, `action`, `action_mode`, `status`, `disconnect`, `button_label_connected` | button only | `action` = URL the button opens; `action_mode: "display"` fetches it and shows the JSON result instead of navigating (use it whenever the URL returns a secret); `status` = URL answering `{connected}` to flip the label; `disconnect` = URL POSTed by a Disconnect button |
| `found_url`, `found_do_url`, `many`, `all_label`, `only_label` | found only | `found_url` answers `{found: [{id, name, kind, note?, actions?: [{do, label}]}]}`; action buttons POST `{id, do}` to `found_do_url`; the value is `{all, only: [{id, name}]}`; `many: false` = pick one |
| `tab` | no | Tab name for grouping fields. Untagged fields land on a "General" tab (shown first); tagged tabs follow in first-seen schema order. The tab strip only renders when there are 2+ groups |

**A secret setting is not kept in your settings file.** A field of `type: "password"`, a field with `widget: "password"`, and a `secret: true` textarea are stored in Sapphire's credential store, scrambled, outside `user/` and outside backups, and kept apart per install (another Sapphire under the same OS user does not see them). Nothing changes for your code: `get_plugin_settings()` and the `settings` your handlers receive still carry the value under its key. Do not read `user/webui/plugins/<name>.json` yourself for it: it is not there. Mark every key, token and password this way, or it sits in plain text in every backup. A key typed before this rule is moved out of the file the next time Sapphire starts.

Widget inference when omitted: `string` -> text, `string` + `options` -> select, `number` -> number spinner, `boolean` -> toggle, `textarea` type -> textarea, `password` type -> password, `list` -> chips with a "+ Add" row, `rows` -> row editor, `found` -> pick list.

### List Fields

`"type": "list"` renders removable chips plus an add row, and saves as a JSON array of strings. By default the add row is free text; to offer a dropdown of valid values, point it at an endpoint:

```json
{
    "key": "scopes_to_tend", "type": "list", "label": "Scopes",
    "default": ["default"],
    "options_endpoint": "/api/plugin/myplugin/scopes",
    "data_key": "scopes", "value_field": "name"
}
```

`data_key` picks the array out of the JSON response (omit if the response IS the array); `value_field` picks the string out of each row (default `name`; rows may also be plain strings). Already-added values are filtered from the dropdown.

### Danger Confirm

Any field can have a `confirm` object that shows a danger dialog when a specific value is selected:

```json
{
    "key": "validation", "type": "string", "label": "Validation", "default": "moderate",
    "confirm": {
        "values": ["trust"],
        "title": "Trust Mode",
        "warnings": ["Warning 1", "Warning 2"],
        "buttonLabel": "Enable Trust Mode"
    }
}
```

### Storage

Settings are stored at `user/webui/plugins/{name}.json` and read via `plugin_loader.get_plugin_settings(name)` (stored values merged over manifest defaults). Secret fields are the exception: they are not in that file (see above), so always read through `get_plugin_settings`, never the file itself. A plugin that opens its own settings file for a key gets an empty value.

**Seeding happens once.** The first time the plugin loads with no settings file, every manifest default is written to that file. From then on stored values win: changing a key's `default` in a later version never reaches anyone who already ran the plugin. A key you *add* later isn't in their file, so it gets its default. To move existing users to a new value, migrate it in code (or use a fresh key name).

---

## Custom Web Settings UI

For settings that need custom JavaScript beyond what manifest settings provide, plugins can ship a `web/` subdirectory.

**Most plugins should use manifest `settings` instead** — it's simpler and requires no JavaScript. Use a custom panel only for complex interactive UIs.

### Manifest

A `web/index.js` file is enough: `settingsUI` defaults to `"auto"`, which picks your panel when that file exists. To be explicit, set the **top-level** key:

```json
{
  "name": "my-plugin",
  "settingsUI": "plugin"
}
```

`settingsUI` lives at the top of `plugin.json`, never inside `capabilities` (a `capabilities.web` block is not read). Values: `"auto"`, `"plugin"`, `"manifest"` (render `capabilities.settings` even though `web/index.js` exists), `"core"`, `"none"`/`null` (no panel).

### Structure

```
user/plugins/my-plugin/
  plugin.json
  web/
    index.js               # Entry point (required)
    style.css              # Optional
```

Assets served at `/plugin-web/my-plugin/index.js`.

### index.js Contract

```javascript
import { registerPluginSettings } from '/static/shared/plugin-registry.js';
import pluginsAPI from '/static/shared/plugins-api.js';

export default {
  name: 'my-plugin',

  init(container) {
    registerPluginSettings({
      id: 'my-plugin',
      name: 'My Plugin',
      icon: '⚙️',
      helpText: 'Configure my plugin',

      render(container, settings) {
        container.innerHTML = `
          <input type="text" id="mp-url" value="${settings.url || ''}">
        `;
      },

      load: () => pluginsAPI.getSettings('my-plugin'),
      save: (settings) => pluginsAPI.saveSettings('my-plugin', settings),

      getSettings(container) {
        return { url: container.querySelector('#mp-url').value };
      }
    });
  },

  destroy() { }
};
```

### Global Save vs self-saving panels

`getSettings` + `save` are how your panel participates in the Settings view's
global **Save Changes** button: it calls `getSettings(container)` and passes the
result to `save(settings)`.

**If your panel persists through its own buttons** (account managers, per-item
CRUD editors — anything using `createAccountManager`), **omit `getSettings` and
`save` entirely.** The global Save button then hides on your tab and shows
"This page saves with its own buttons" instead.

Never register stub callbacks like `getSettings: () => ({})` with a no-op
`save` — the global button will report "settings saved" while writing nothing,
and users lose edits believing they saved (the 2026-07-04 two-save-buttons
bug, which shipped in eight plugins by copy-paste before being caught).

---

## Settings API

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/api/webui/plugins/{name}/settings` | Read settings |
| PUT | `/api/webui/plugins/{name}/settings` | Save settings: the keys you send are merged over what is stored (a shallow merge, other keys are kept). Body `{"settings": {...}}` or the bare object |
| DELETE | `/api/webui/plugins/{name}/settings` | Reset to defaults |

### Settings an API token may not change

A setting that names a program to run, lifts a sandbox or a permission, or opens a door should be changed by the person at the screen, not by a script holding an API token. List its key in the manifest:

```json
"capabilities": {
  "browser_only_settings": ["custom_commands", "allow_everyone"],
  "settings": [ ... ]
}
```

A PUT that carries one of those keys answers **403** to an API token and writes nothing; a signed-in browser saves it as usual, and a token can still change the plugin's other settings. Reading the whole settings file (`GET`) and resetting it (`DELETE`) take a signed-in browser: the file is served unmasked, and a reset would undo the closed keys with everything else. A key the plugin keeps in its settings file without declaring it (a list it manages through its own routes) can be listed too.

## Reference for AI

PLUGIN SETTINGS:
- Manifest: `capabilities.settings` = [{key (required, unique in plugin), type (required: string|number|boolean|list|rows|found), label (required), default (required), help?, widget? (textarea|password|select|radio|button|rows|found|list), options? ([{label, value}] for select/radio), placeholder?, min?/max? (number), rows? (textarea height), secret? (textarea never echoed), hidden? (never rendered/saved on the Plugins page), columns?/add_label? (rows), button_label?/action?/action_mode? ('display' = fetch + show JSON, else navigate)/status?/disconnect? (button), found_url?/found_do_url?/many?/all_label?/only_label? (found), show_if?, confirm?, tab?}].
- Widget inference when omitted: string->text, string+options->select, number->spinner, boolean->toggle, type "textarea"->textarea, type "password"->password, list->chips with add row.
- `tab` groups fields; untagged fields land on "General" (first); tab strip renders only with 2+ groups.
- List fields save as a JSON array of strings; optional dropdown add row via options_endpoint (API URL), data_key (picks array from response; omit if response IS the array), value_field (default "name"; rows may be plain strings). Added values are filtered from the dropdown.
- `confirm` on any field: {values: [...], title, warnings: [...], buttonLabel} — danger dialog when a listed value is selected.
- Seeding: on first load with no settings file, all manifest defaults are written to user/webui/plugins/{name}.json; stored values win afterwards, so a changed default never reaches existing users (a newly added key does get its default).
- `capabilities.browser_only_settings` = [keys]: a PUT carrying one of them is 403 for an API token (nothing written); a signed-in browser saves as usual. For a setting that names a program to run, lifts a sandbox or permission, or opens a door.
- Storage: user/webui/plugins/{name}.json. Python read: `plugin_loader.get_plugin_settings(name)` (stored values merged over manifest defaults). Secret fields (password type or widget, secret textarea) are NOT in the file: read them only through `get_plugin_settings`. REST: GET/PUT/DELETE `/api/webui/plugins/{name}/settings` (DELETE = reset to defaults).
- Custom JS settings UI: `web/index.js` (auto-detected), or explicit TOP-LEVEL `"settingsUI": "plugin"` (`capabilities.web` is never read; settingsUI values auto|plugin|manifest|core|none|null); served at /plugin-web/{name}/index.js; `export default {name, init(container), destroy()}` calling registerPluginSettings({id, name, icon, helpText, render(container, settings), load, save, getSettings(container)}).
- Global Save contract: getSettings+save wire the panel to the Settings view's global Save button. Panels that persist through their OWN buttons must OMIT both (the global button then hides for that tab). NEVER register stub getSettings/save — it reports "saved" while writing nothing.
