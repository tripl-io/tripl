---
title: Check code against the plan (tripl check)
---

# Check code against the plan: `tripl check` {#tripl-check}

The plan and the code drift apart because nothing checks one against the other.
A misspelled event name, a field the plan does not know, or a value outside a
property's documented set is cheap to fix in a pull request. Found in the
warehouse a week later, it costs a backfill and a broken chart.

`tripl check` reads your tracking calls and asks the tripl instance whether each
one matches the plan. It works in two modes:

- **Static** (the default): it scans source files for tracking calls, pulls out
  the event name and the field values written as literals, and validates them.
- **Payload** (`--payloads FILE`): it validates events that were actually sent,
  captured from tests or a staging run.

Both modes send what they find to the same server-side validator,
[`POST /projects/{slug}/plan/validate`](./agent-api-guide.md#plan-validation), so
the CLI, a CI job and your own tools all get the same verdict. The command only
reads the plan. A read-only `tk_r_` key is enough.

For the flags, see [`tripl check`](../run/cli.md#tripl-check) on the CLI page.
To run it on every merge request, in GitLab, GitHub or any other CI, see
[Check tracking code in CI](../how-to/check-tracking-in-ci.md).

## How it finds your tracking calls {#how-it-finds-calls}

Every app tracks events in its own way. Most teams wrap an SDK in a function of
their own, and different kinds of events often go through different wrappers.
For example, one wrapper sends structured events, another sends screen views,
and older code calls the SDK directly with a flat event name. So you configure
the check **per plan event type**. For each type, you say which functions track
it and which argument carries which plan field.

**Your own wrapper functions come first.** They are the main part of the
config. Presets for the Segment, Amplitude and Snowplow SDKs are included for
code that calls an SDK directly (see [Presets](#presets)).

The scanner does not compile your code. It reads calls as text:

- It matches a configured function name, then reads the whole argument list up
  to the matching closing parenthesis, even when the call spans several lines.
- It reads string literals, including escapes and interpolation.
- It reads named arguments (Swift argument labels, Kotlin named arguments,
  object keys in a JS object literal) and positional ones.

It supports these languages, chosen by file extension:

| Language | Extensions |
|----------|------------|
| Swift | `.swift` |
| Objective-C | `.m`, `.mm`, `.h` |
| Kotlin | `.kt`, `.kts` |
| Java | `.java` |
| TypeScript / JavaScript | `.ts`, `.tsx`, `.js`, `.jsx`, `.mjs`, `.cjs` |

A value is **literal** when the scanner can read it from the source: a string
literal, a number, an enum case or a string constant whose value it can find,
a call to a function that returns a string literal from every `return` (see
[Enum sources](#enum-sources)), constants joined with
`+` (see [Formats and concatenations](#formats)), an `if`, `when`, `switch`,
ternary, `?:` or `??` over constants, or a local set once to a constant (see
[Conditionals and locals](#conditionals)). Anything else is **dynamic**: a
parameter, any other local variable or function call, or a value computed at
run time. A dynamic
value is sent as `null`, which means "unknown at scan time". A dynamic value is
never an error. `tripl check --list` shows what the scan reads from each call,
and why it does not read a value (see [List what the scan reads](#list)).

A call where nothing at all is literal (no name, no field value) is not sent
to the validator. It is counted with status `dynamic`, and listed only with
`--strict`.

## The config file {#config-file}

The check reads the nearest `.tripl/check.yml` (or `check.yaml`, or
`check.json`) in the current directory or a parent directory. The search stops
at the repository root, the first directory that holds `.git`. Use
`--check-config PATH` to read another file. The file holds no secrets: the
instance URL and API key come from the usual
[CLI configuration](../run/cli.md#configuration) (`TRIPL_BASE_URL`,
`TRIPL_API_KEY`).

Here is a full example for an app that:

- sends structured events (`category` / `action` / `label`) through its own
  wrapper,
- sends screen views through a second wrapper,
- still has older code that calls a flat `logEvent("name", parameters: …)`,
- has a few direct Segment calls left over from a migration.

```yaml
# .tripl/check.yml
project: shop                 # project slug; --project overrides it
branch: checkout-redesign     # optional; --branch overrides it. Omit to check against main.

sources:
  - "App/**/*.swift"
  - "App/**/*.m"
  - "web/src/**/*.ts"
exclude:
  - "**/Tests/**"
  - "**/*.generated.swift"
  - "web/src/**/*.test.ts"

# Where rawValues for enum shorthand (.checkout) and qualified cases
# (AppEvents.Category.checkout.rawValue) are declared.
enums:
  - file: "App/Analytics/AppEvents.swift"
    languages: [swift]

event_types:
  # Plan event type "se": structured events. Its name rule is
  # "{category}:{action}:{label}", so the three fields together are the identity.
  se:
    calls:
      # Swift: Analytics.shared.log(category: .checkout, action: "tap", label: "pay_button",
      #                             properties: ["plan": "annual"])
      - function: "Analytics.shared.log"
        args:
          category: category
          action: action
          label: label
          properties: properties
      # Objective-C: [MyTracker trackWithCategory:@"checkout" action:@"tap" label:@"pay_button"];
      - objc_selector: "trackWithCategory:action:label:"
        positional: [category, action, label]
      # TypeScript: track("checkout", "tap", "pay_button", { plan: "annual" })
      - pattern: "^(tracker\\.)?track$"
        positional: [category, action, label, properties]

  # Plan event type "page": screen views, identified by type and id.
  page:
    calls:
      # Swift: Analytics.shared.screen(type: "paywall", id: offer.id, extra: ["source": "onboarding"])
      - function: "Analytics.shared.screen"
        args:
          type: type
          id: id
          extra: properties

  # Plan event type "legacy": flat event names, no name rule.
  legacy:
    calls:
      # Swift: Analytics.shared.logEvent("promo_banner_shown", parameters: ["slot": "home"])
      #        Analytics.shared.logEvent("promo_sheet_\(sheetId)_shown")
      - function: "Analytics.shared.logEvent"
        name_arg: 0
        args:
          parameters: properties
      # Objective-C: [MyTracker logEvent:@"promo_banner_shown"];
      - objc_selector: "logEvent:"
        name_arg: 0

  # Plan event type "track": events sent straight to Segment.
  track:
    preset: segment_track
```

### Keys {#config-keys}

| Key | Meaning |
|-----|---------|
| `project` | The project slug. **Required** unless you pass `--project`. |
| `branch` | Optional. A plan branch, by name or id, matched exactly the way [`tripl plan --branch`](../run/cli.md#the---branch-flag) matches it. Omit it to check against the live main plan. `--branch` on the command line overrides it. A branch nobody made fails the run (exit 2). |
| `branch_if_exists` | Optional. A plan branch to check against while it exists and is open; the run checks against the live main plan when no branch has that name or id, or the branch is merged or closed, and says so. See [Plan branches in CI](#plan-branch-ci). `--branch`, `--branch-if-exists` and the `TRIPL_PLAN_BRANCH` environment variable override it. Not together with `branch` or `revision`. |
| `plan_branch_pattern` | Optional. A regular expression that finds the plan branch name inside the name `branch_if_exists`, `--branch-if-exists` or `TRIPL_PLAN_BRANCH` gives: its first match, or its group 1 (`'[A-Z]+-[0-9]+'` finds `ABC-123` in `feature/ABC-123_new-paywall`). Without it the name is matched exactly. No match checks against the live main plan and says so; never applied to `branch` or `--branch`. See [Plan branches named after the tracker task](#plan-branch-pattern). `--plan-branch-pattern` and the `TRIPL_PLAN_BRANCH_PATTERN` environment variable override it. |
| `revision` | Optional. The id of a stored plan revision to check against instead of the live plan. See [Pin the plan](#pin). `--revision` overrides it. Not together with `branch`. |
| `root` | Optional. The directory that `sources`, `exclude` and `enums` globs start from, relative to the base directory. The base directory is the one that holds `.tripl/` (for a config file outside a `.tripl/` directory, the file's own directory). Default: the base directory. |
| `sources` | Glob patterns for the files to scan, relative to `root`. `**` matches any number of directories, and `{a,b}` matches either alternative, each a glob of its own (`{src/**,web/**}`, `**/{*.test,*.spec}.ts`). Default: `**/*`, every file in a supported language. |
| `exclude` | Glob patterns for files to skip, even when a `sources` pattern matches them. They are added to the built-in excludes: `.git`, `node_modules`, `Pods`, `Carthage`, `DerivedData`, `.build`, `build` and `dist` directories, and `*.min.js` files. |
| `enums` | Files that declare the enums your calls use: a glob string, or `{file: GLOB, languages: [...]}`. See [Enum sources](#enum-sources). |
| `lint` | Optional. Checks of names and keys that need no plan: see [Lint names and keys without a plan](#lint). Without it nothing is linted. |
| `event_types` | One entry per **plan event type name** (the name `tripl plan types` prints). Each entry has `calls`, a `preset` (or a list under `presets`), or both. With both, your own `calls` are tried first. A `preset` and a `presets` list can be combined: the `preset` comes first. An entry with neither is a config error. |

An `event_types` entry can also have `field_map`, which renames targets to
plan field names for every call of the type, presets included. Use it when a
preset's field names differ from your plan's (see [Presets](#presets)):

```yaml
event_types:
  se:
    preset: snowplow_structured
    field_map:
      category: event_category   # the preset's `category` is the plan field `event_category`
      action: event_action
```

Each item under `calls` describes one way this event type is tracked:

| Key | Meaning |
|-----|---------|
| `function` | A dotted callee, for example `Analytics.shared.log`. It matches whole segments from the right, so `Analytics.shared.log` also matches `app.Analytics.shared.log`, but not `MyAnalytics.shared.log`. The match is case-sensitive. Whitespace, `()` and `[]` in the callee are ignored. So are type arguments written before a call's parentheses in TypeScript and Kotlin: `analytics.logEvent<Props>(…)` is a call of `analytics.logEvent`. An optional call is a call too: TypeScript `analytics.logEvent?.(…)` and Swift `analytics.track?(…)`. In Swift, a type's initializer called by name matches as the type: `ScreenView` also matches `ScreenView.init(screen: name)`, `ScreenView.self.init(screen: name)` and `Outer.ScreenView.init(…)`, the same call as `ScreenView(screen: name)`. So does an implicit `.init(screen: name)` whose type is written right before it: `let view: ScreenView = .init(…)` (or `var`, or an optional `ScreenView?`), a parameter's default value `view: ScreenView = .init(…)`, and the whole body of `var view: ScreenView { .init(…) }` or `func make() -> ScreenView { .init(…) }`. That takes a type name with a capital first letter, as Swift writes them; `self.init`, `super.init` and `Self.init` are matched only by a spec that names them, and an implicit `.init(…)` with no type written there (an argument `track(.init(…))`, `return .init(…)`, an assignment `view = .init(…)`, a generic type, or a generic placeholder or associated type the file declares, as in `func log<Event: Trackable>(e: Event = .init(…))`) by one for `init`. |
| `pattern` | A regular expression (Python syntax) that must match the **whole** normalised callee. The callee is normalised by dropping whitespace, `?` and `!`, and the arguments of intermediate calls, so `Amplitude.instance().logEvent` reads `Amplitude.instance.logEvent`. Use it when the receiver varies (`tracker.track`, `this.tracker.track`). In Swift, a type's initializer called by name also matches when the type alone does: a pattern that matches `ScreenView` matches `ScreenView.init(…)`, `ScreenView.self.init(…)` and an implicit `.init(…)` whose type is written right before it (`let view: ScreenView = .init(…)`) too, as [`function`](#config-keys) does. |
| `objc_selector` | An Objective-C selector, for example `trackWithCategory:action:label:`. It matches a message send with exactly these selector parts. |
| `receiver` | Only with `objc_selector`: a regular expression the receiver must contain (`re.search`), for example `(?i)tracker`. |
| `args` | Maps an **argument label** (Swift label, Kotlin named argument, a key of the `object_arg` object, or the label of an Objective-C selector part) to a **target**. |
| `positional` | Targets for unlabelled arguments, in order. For `objc_selector`, targets for the selector's arguments, in order. |
| `chain` | Builder method to target, for calls followed by a chain such as `.label("x")`. |
| `object_arg` | The position of an argument that is an object literal of labelled values, as in `trackStructEvent({category, action})`. Nested keys read as `a.b`. |
| `name_arg` | Shorthand for the target `name`: an argument position (`0` is the first argument) or a label. It maps that one argument on top of `args`, or of the default label mapping when there is no `args`, so the call's other labels are still read. |
| `properties_arg` | Shorthand for the target `properties`, the same way. |
| `languages` | Optional. Limit the call to these languages, for example `[swift, objc]`. |
| `labels` | Optional. Argument labels the call must carry, for example `[eventName]`: a Swift label, a Kotlin named argument or an Objective-C selector part, written as in the code without the `:` or `=`. Use it when one callee has overloads that send different events. See [Overloads of one callee](#overloads). |
| `set` | Optional. Target to a constant value every matched call sends for it, for a helper that fixes a field in its own body, for example `{category: auth}`. See [Values a helper fixes](#fixed-values). |
| `compose` | Optional. Target to a template that builds its value from several arguments, for example `{page: "{screen}/{id}"}`. See [Fields built from several arguments](#composed-fields). |

A **target** is one of:

- a plan field name;
- `name`: the event's name or identity, for event types identified by a flat name;
- `name:iglu`: the event name inside an Iglu schema URI (`iglu:com.acme/button_click/jsonschema/1-0-0` gives `button_click`);
- `properties`: a free-form dictionary. When it is a literal (a Swift or
  Objective-C dictionary, a JavaScript object, Kotlin `mapOf(…)` or
  `bundleOf(…)`, Java `Map.of(…)`, or Android's `Bundle().apply {
  putString(K, v) }` written in the call), its keys are checked as field names
  and its literal values like any other field value. A `Bundle().apply { … }`
  block is read only when it holds nothing but `putX(key, value)` calls;
  anything else in it (an `if`, a loop, `putAll`) leaves the properties
  unread, since it may add keys the scan cannot see;
- `field:<x>`: the plan field literally called `name` or `properties`;
- `null`: ignore the argument.

Each call needs exactly one of `function`, `pattern` or `objc_selector`.
Everything else is optional. Without `args`, a label maps to the field of the
same name, except the usual labels for the name (`name`, `event`, `eventName`,
`event_name`, `eventType`, `event_type`) and for the property dictionary
(`properties`, `props`, `parameters`, `params`, `eventProperties`,
`event_properties`, `attributes`, `extras`). An Objective-C selector part maps
to the word after `With`, so `trackWithCategory:` gives `category`. With
`args`, only the listed labels are read.

### Overloads of one callee {#overloads}

A call spec matches the callee, not the arguments: `logger.log(category:
"settings", action: "open")` and `logger.log(eventName: "settings_opened")`
both read as `logger.log`. Without `labels`, the first spec that matches takes
both calls, and the overload it was not written for reads nothing. Name the
labels an overload carries and each call goes to its own spec, even in
another event type:

```yaml
event_types:
  se:
    calls:
      # Swift: logger.log(category: "settings", action: "open")
      - function: "logger.log"
        args: {category: category, action: action}
  legacy:
    calls:
      # Swift: logger.log(eventName: "settings_opened", parameters: ["source": "menu"])
      - function: "logger.log"
        labels: [eventName]
        args: {eventName: name, parameters: properties}
```

- A spec with `labels` matches only a call that carries **every** label it
  lists; other labels may be there too. A label is written as in the code:
  `eventName` for Swift `eventName:` and Kotlin `eventName =`.
- Of the specs that match a call, the one that lists the **most** labels wins,
  whatever its place in the file. Among specs with as many labels, the first
  one wins, as it always has. So a spec without `labels`, like `se` above,
  keeps the calls that no labelled spec takes.
- An unlabelled argument (Swift `_`) has no label to list, and `_` itself is
  a config error: give the labelled overload its `labels` and leave the other
  one without.
- For an `objc_selector` the selector already names every part, so
  `logEventName:parameters:` and `logCategory:action:` never match the same
  message. `labels` there must be parts of the selector (`[logEventName]`);
  any other label is a config error, since the spec would match nothing.
- `labels` only picks the spec; `args`, `positional` and the default label
  mapping still say where each argument goes.
- Only the arguments inside the parentheses count. The label of a Swift
  trailing closure written after them (`} onError: { … }`) is not one a spec
  can list.
- A label may use letters of any script (`acción`), as the code does; a
  Swift or Kotlin backquoted name is written without its backquotes.

A single label can be written without the brackets (`labels: eventName`). A
`labels` that is empty, is neither a label nor a list of labels, names `_` or
something else that is not an identifier, lists a label twice, or names a part
an `objc_selector` does not have is a config error (exit 2).

### Values a helper fixes {#fixed-values}

A feature helper often fixes one field in its own body and takes the others
as arguments: `logAuthEvent(action:label:)` always sends category `auth`. Its
calls never pass the category, so a call spec that maps only arguments leaves
that field out. `set` gives the field its value:

```yaml
event_types:
  se:
    calls:
      # Swift: logAuthEvent(action: "login", label: "email")
      #   func logAuthEvent(action: String, label: String) {
      #       Analytics.shared.log(category: "auth", action: action, label: label)
      #   }
      - function: "logAuthEvent"
        args: {action: action, label: label}
        set: {category: auth}
```

- A key is a target, as in `args`: a plan field, `name` (for a helper that
  sends one flat event) or `field:<x>`. `properties`, `name:iglu` and
  `value:number` cannot be set. The event type's `field_map` applies, as it
  does to every target.
- A value is one string, read as if the call had passed it as a literal: it
  is checked against the field's allowed values and builds the identity like
  one. A number or `true` must be quoted (`"1"`).
- A target that `set` gives and that an argument is also mapped to (in
  `args`, `positional`, `chain`, `name_arg` or `properties_arg`, after
  `field_map`) is a config error (exit 2), and so are two `set` keys that
  `field_map` leads to one field. `set: {name: …}` beside an argument mapped
  to `name:iglu` is one too: both give the event name. An argument mapped to
  `null` is not mapped. Without `args`, a label that the default mapping leads to a
  set field is overridden by `set`: the helper sends its own value.
- A call that passes no value the scan can read is still sent when a field
  is set, because that field is known.
- [`--list`](#list) marks a set value with `(set)` on the call's line
  (`category=auth (set)`), and the JSON says so in `read.from_spec`.

### Fields built from several arguments {#composed-fields}

Some wrappers send one field made of several arguments: a screen view whose
page is `"<screen>/<id>"`, built from `screen:` and `id:`. `args` maps one
argument to one field, so it cannot say that. `compose` builds the field from
a template that names the arguments in braces:

```yaml
event_types:
  pv:
    calls:
      # Swift: trackScreen(screen: "paywall", id: "annual")   sends page "paywall/annual"
      - function: "trackScreen"
        args: {screen: screen, id: null}
        compose: {page: "{screen}/{id}"}
```

- A placeholder names an argument the way `args` and `positional` do: a
  label (a Swift label, a Kotlin named argument, an Objective-C selector
  part, or a key of the `object_arg` object, with nested keys as `{a.b}`), or
  a position, counted as `positional` counts them (`{0}` is the first
  argument when it has no label; for an `objc_selector`, its first argument
  whatever the label). Java has no
  labels, so it uses positions. Write `{{` and `}}` for a literal brace.
- An argument a template names may also be mapped to a field of its own, as
  `screen` is above. It does not count as `not mapped:` in [`--list`](#list).
  When it is a choice, both fields take the same branch: with `screen: c ?
  "a" : "b"`, the check sends `screen` `a` with page `a/…` and `b` with
  `b/…`, never `a` with `b/…`. The template reads it as its own field does,
  so a Swift implicit member such as `.paywall` is the same enum case in
  both.
- The field is text when every part the template names is a literal, and
  one of several values when a part is a [choice between
  constants](#conditionals): every combination is checked, as for a
  concatenation in the code. An interpolated part keeps its `${…}` hole.
  When any part is dynamic, the whole field is dynamic, with that part's
  reason: `--list` explains it as it would the argument, and a parameter
  there puts the function among the [forwarders](#list-forwarders). A part
  that is a dictionary, or more than 50 combinations, makes it a
  `concatenation`.
- A call that does not pass an argument the template names, or passes
  `null`, does not send the field, just as a mapped argument it does not pass
  sends nothing. This holds without `args` too: the helper builds the field
  itself, so an argument that the default mapping would lead to it (a
  `page:` label for `page`) is not read as that field.
- A key is a target, as for [`set`](#fixed-values): a plan field, `name` or
  `field:<x>`, after `field_map`. A template that is not a string, has a lone
  `{` or `}`, names something other than a label or a position, names no
  argument at all (a constant goes under `set`), names a nested key without
  `object_arg`, or names a part or position an `objc_selector` does not have
  is a config error (exit 2), and so is a target that an argument is also
  mapped to (`name:iglu` counts as `name`), that `set` also gives, or that a
  second `compose` key leads to through `field_map`.
- `--list` marks a built value with `(compose)` on the call's line
  (`page=paywall/annual (compose)`), and the JSON says so in `read.from_spec`.

### Structured events and flat names {#identity}

Each event in the plan has an **identity**. For an event type with a **name
rule** (the scan's event name format, for example `{category}:{action}:{label}`),
the identity is built from the field values. `category: "checkout"`,
`action: "tap"` and `label: "pay_button"` give `checkout:tap:pay_button`. That is
the event the check looks for. For an event type with no name rule, the identity
is the event's name, and you point `name_arg` at it.

If a value that the name rule needs is dynamic, it becomes a `${…}` token (a
**hole**) in the identity: `category: "checkout"`, `action: .tap` from an
unknown enum, `label: "pay_button"` give `checkout:${action}:pay_button`. A
hole matches whatever the plan has in that place, and the fields the call can
read are still validated. When the identity matches no planned event:

- **Fully literal** (no holes): `unknown_event` is an **error**.
- **Some holes, some literal text**: `unknown_event` is a **warning**. The
  scanner cannot prove the call sends an unplanned event, only that nothing it
  could read matches one.
- **Only holes** (and separators), such as `${category}:${action}:${label}`:
  the call identifies nothing, so it is not matched and gets no finding.

A payload in [payload mode](#modes) is what the app actually sent, so its
values are never holes, and an identity that matches nothing is always an
error.

## Presets {#presets}

Presets cover the common SDK calls. A preset is written in the same vocabulary
as your own `calls` and goes through the same validation. Its targets are the
canonical field names `category`, `action`, `label`, `property`, `value`, `id`
and `type`. If your plan names a field differently, rename it with
[`field_map`](#config-keys) on the event type.

A preset matches its SDK's receiver by name: `analytics.track` and
`Analytics.shared.track` match `segment_track`, while `tracker.track` does not.
Singleton accessors such as `.shared`, `.instance()` and `.getInstance()`
between the receiver and the method are allowed.

| Preset | Matches | Maps |
|--------|---------|------|
| `segment_track` | `.track(…)` on a receiver whose name contains `analytics` or `segment`: `analytics.track("Name", {…})` (JS/TS, Kotlin, Java), `analytics.track(name: "Name", properties: […])` (Swift); Objective-C `track:properties:` and `track:` sent to such a receiver | the first argument, or the `name` / `event` label, to the event name; the second, or `properties`, to `properties` |
| `amplitude_log_event` | `.logEvent(…)` or `.track(…)` on a receiver whose name contains `amplitude`: `amplitude.track("Name", {…})`, `Amplitude.instance().logEvent("Name", withEventProperties: […])`, `amplitude.track(eventType: "Name", eventProperties: […])`; Objective-C `logEvent:withEventProperties:` and `logEvent:` | the first argument, or `eventType` / `event_type`, to the event name; the second, or `eventProperties` / `event_properties` / `withEventProperties`, to `properties` |
| `snowplow_structured` | `Structured(category: "c", action: "a")` (also `SPStructured`, `StructuredEvent`, `Structured.builder()`, and in Swift `let event: Structured = .init(…)`) with chained `.label(…)` / `.property(…)` / `.value(…)`; JS `trackStructEvent({category, action, label, property, value})`; Objective-C `[[SPStructured alloc] initWithCategory:action:]` | `category`, `action`, `label`, `property` and `value` to the fields of the same names |
| `snowplow_screen_view` | `ScreenView(name: "Home", screenId: …)` (also `SPScreenView`, `ScreenView.builder()`, and in Swift `ScreenView.init(…)` or `let view: ScreenView = .init(…)`); JS `trackScreenView({name, id})`; Objective-C `[[SPScreenView alloc] initWithName:screenId:]` | the screen name to the **event name**; the screen id (`screenId` or `id`) to the field `id`; `type` to the field `type` |
| `snowplow_self_describing` | `SelfDescribing(schema: "iglu:…", payload: […])` (also `SPSelfDescribing`, `SelfDescribingJson`, and in Swift `let event: SelfDescribing = .init(…)`); JS `trackSelfDescribingEvent({event: {schema, data}})`; Objective-C `initWithSchema:payload:` | the Iglu schema's name segment to the event name; `payload` / `data` / `eventData` to `properties` |

To start a call spec of your own from a preset, print it.
`tripl check --print-preset segment_track` prints the preset's call specs as
YAML, after two comment lines:

```text
# preset segment_track: paste these under an event type's calls: in place of preset: segment_track, then edit them.
# If this is the event type's first preset and its codegen: block has no style:, set style: named in it; codegen took that style from this preset.
```

Paste the specs under an event type's `calls:` in place of
`preset: segment_track`, then edit them. If that was the event type's first
preset and its `codegen:` block has no `style:`, set the `style:` the second
line names in it: [`tripl codegen`](./codegen.md#styles) took the style from
the first preset's name, which the pasted specs do not carry. Otherwise leave
the block as it is: a `style:` it sets is the one codegen uses, and a preset
after the first gave no style. `--print-preset` without a name prints every
preset. It needs no config and no key.

## Enum sources {#enum-sources}

Wrappers often take enum cases instead of strings:

```swift
Analytics.shared.log(category: .checkout, action: .tap, label: "pay_button")
Analytics.shared.log(category: AppEvents.Category.checkout.rawValue, action: "tap", label: "pay_button")
```

List the files that declare those enums under `enums`, and the scanner reads
their raw values:

```swift
// App/Analytics/AppEvents.swift
enum AppEvents {
    enum Category: String {
        case checkout                    // raw value "checkout" (the case name)
        case onboarding = "onboarding_v2"
    }
}
```

- **Shorthand** (`.onboarding`) resolves by case name across every enum the
  sources declare.
- **Qualified cases** (`AppEvents.Category.onboarding`, with or without
  `.rawValue`) resolve through the enum's name.
- A shorthand case declared in two enums with **different** raw values is
  ambiguous. The scanner treats it as dynamic rather than guess (`--list`
  gives it the reason `ambiguous_constant`). Use the qualified form in that
  call, or rename one of the cases.
- A case the sources do not declare is also dynamic.

**String constants** resolve the same way, by their qualified name:
`const val X = "y"` (Kotlin, also inside an `object` or a `companion object`;
a named companion's constants resolve as `Outer.X`, `Outer.Name.X` and
`Name.X`), `static final String X = "y"` (Java), `static let x = "y"` inside a
type, a computed property that returns one string literal inside a type
(`static var x: String { "y" }`, or `{ return "y" }`), and `let x = "y"` at
file scope (Swift), `const X = "y"`, `const Events = { X: "y" }` objects and
the objects inside them (`Events.Screen.Home` for
`{ Screen: { Home: "home" } }`, up to four levels), and a class's
`static readonly X = "y"` (TypeScript), `NSString *const X = @"y"` and
`#define X @"y"` (Objective-C). So `logEvent(Analytics.Event.PlayStart)` is read
as the constant's value.

A **bare name** resolves to a constant declared at file scope. In Kotlin and
Java it also resolves inside the type that declares it: `logEvent(PLAY_START)`
in a method of `Analytics` (or of a class nested in it) reads `Analytics`'s own
`PLAY_START`, from a `companion object`, an `object` or a `static final` field,
even when a file-scope constant has the same name, as in the code. Only a name
written like a constant is looked up that way (`PLAY_START`, `PlayStart`,
`kPlayStart`), and not when a parameter of the function around the call, or a
local declared before it in that function, has the same name. In Swift, write `Self.playStart` for a member
of the type around the call; a bare `playStart` is not read.

A parameter or a local hides a constant of its name, in any language and
whatever the case of the name: in `func show(name: String) { log(name) }` the
call sends what the caller passed, not the file-scope `name` of any file, so
the value is dynamic. So do a lambda's or a closure's parameter (`(name) =>`,
`{ name -> }`, `{ name in }`), a loop variable (`for name in …`, `for (const
name of …)`), a `catch` clause's name, a destructured name, and a local the
scan does not read (`val name = compute()`, a TypeScript `let`, Swift's `if
let` and `guard let`), up to the end of the block that declares it. A
parameter hides the constant inside its own function only: a function with no
body (a TypeScript overload signature, an interface's or a protocol's
requirement) or with an expression body (`fun pick(name: String) = …`) hides
nothing in the code after it. A local set
once to a constant is read as that constant, as described under
[Conditionals and locals](#conditionals).

Only declarations that cannot be reassigned are read: a stored `var` (Swift or
Kotlin), a TypeScript `let`, `var` or `static` that is not `readonly`, a Java
`String` field that is not `final`, and an Objective-C pointer without `const`
before its name (`static NSString *X`) are not, because the code can change
them before the call, so a reference to one is dynamic rather than checked
against its initial value. A Swift computed property at file scope is not read
either: a bare name is looked up across every scanned file, so any `log(name)`
would read it.

**Functions** declared to return a string, whose every `return` is a string
literal, resolve to that set of strings, and the call is checked once for each
of them: Swift `func f() -> String`, Kotlin `fun f(): String` or an `= "…"`
expression body, Java `String f()`, and TypeScript `function f(): string`. A
Swift function may be `async`, `throws` (`throws(E)` too) or `rethrows` and
have a `where` clause, and a Java method a `throws` clause. One `return` of
anything else makes the function dynamic.

In TypeScript and JavaScript, class and object-literal methods are read too,
and a `const` set to a function: `const f = () => "x"`, `const f = (): string
=> "x"` and `const f = function () { return "x" }`. A function or method with
no return type is read when its body ends in `return` of a string literal,
every other `return` is one too, and it holds no nested function (an arrow
or a `function`, whose `return` is not its own); an arrow's expression body
when it is one string literal. A function that may also return nothing
(`if (a) { return "x" }` and no `return` after it) stays dynamic.

These are not read, so a call to one is dynamic: a Kotlin extension function
(`fun Screen.f()`) or one with type parameters (`fun <T> f()`), Objective-C
functions, a TypeScript or JavaScript function declared to return something
other than a string, an `async` function, a generator, a getter, and a
function held by a `let` or `var`, which can be set to another function before
the call. Two functions of one name with different results (two classes'
`label()` methods) leave a call of that name dynamic: the scan does not know
which one is called. The receiver is not looked at, so this holds for any two
TypeScript functions or methods of one name, even when only one of them is
read: a `function screenName(): string` and a class's `screenName()` that
returns a variable make `screenName()` dynamic. Overload signatures,
`declare function` and abstract methods have no body and do not count. A
TypeScript method named like one every value has (`toString`, `valueOf`,
`toLocaleString`, `toJSON`) is never read, since a call of that name is most
often the built-in one, which the scan does not see.

Every scanned source file is read for enums, constants and functions too, so
`enums` is needed only for files outside `sources`. A file listed under `enums`
that also matches `exclude` is not read.

### Conditionals and locals {#conditionals}

A name picked from constants by `if`, `when` or a ternary is read as a choice,
and the call is checked once for each value, as for a function with several
`return`s:

```kotlin
analytics.logEvent(if (premium) Events.PAYWALL_PRO else Events.PAYWALL)
analytics.logEvent(
    when (source) {
        Source.PUSH -> "open_from_push"
        Source.LINK, Source.SHARE -> { "open_from_link" }
        else -> "open"
    }
)
```

The forms read are Kotlin `if (…) a else b` (with `else if` chains and
`{ … }` branches) and `when` (with or without a subject), Swift's
`if … { a } else { b }` expression, `c ? a : b` in Swift, Java, TypeScript
and Objective-C, Java's arrow-form `switch` expression
(`case A, B -> "x";`, or a `{ yield "x"; }` block) and Swift's `switch`
expression (`@unknown default:` too), and Kotlin's `a ?: b` and Swift's
`a ?? b`, chained or not, each side read as one of the values. A `switch`
branch that only throws yields no value and is left out. Every branch must be
a constant: a literal, a constant the scan resolves, or another such choice.
One branch that is anything else (a variable, a template with a `${…}` token,
`null`, a call such as `fatalError()`), an `if` without `else`, Java's colon
form of `switch` (its cases fall through), a TypeScript or Objective-C
`switch` (a statement, not a value), or more than 50 values leave the whole
value dynamic (reason `conditional` in [`--list`](#list-reasons)), and so
does a lambda whose body is a ternary or a fallback (`x => x ? "a" : "b"`):
the argument is a function, not one of its results. A fallback whose left
side is a variable (`name ?: "home"`) is dynamic for the same reason.

A choice used as a part of a [concatenation or a format](#formats) is read
too, as one value per combination of the choices:

```java
analytics.logEvent("open_" + (fromPush ? "push" : "link"));     // open_push, open_link
analytics.logEvent(String.format("%s_%s", a ? "x" : "y", Events.SHOWN));
```

More than 50 combinations leave the value dynamic, with the reason the
concatenation or the format would have (`concatenation` or `format`). The
rules for one value hold for each choice: a number before the first string
literal of a concatenation may be a sum, and a `%d` takes only whole numbers,
so either leaves the value dynamic.

A **local** set to a constant is read where it is used, in plain `tripl check`
as in `--list`:

```kotlin
fun onPaywallShown(premium: Boolean) {
    val screen = Screens.PAYWALL                  // "paywall"
    analytics.logEvent("${screen}_shown")         // read as paywall_shown
    val event = if (premium) Events.PAYWALL_PRO else Events.PAYWALL
    analytics.logEvent(event)                     // checked as both constants
}
```

A local counts when it cannot be reassigned (Kotlin `val`, Swift `let`,
TypeScript `const`, or a Java typed local such as `String event = …;` that the
function never assigns again), and the named function around the call declares
it exactly once, earlier, in a block that is still open at the call, and
binds the name nowhere else: not as a parameter, another local, a lambda,
closure, loop or `catch` variable, or a destructured or `case let` pattern
name. Its initializer must be written with the declaration (`val x: String`
set on a later line is not read) and be a constant, or a conditional over
constants as above; a local set from another
such local is read too. A local wins over a constant of the same name, as it
does in the code. Anything else stays dynamic, with the reason `local` in
`--list`: a `var`, a TypeScript `let`, a Swift `if let`, a local declared in a
block that closed before the call or in a lambda, and a local in Objective-C.

### Formats and concatenations {#formats}

A name built from a template is read too. Each part the scan cannot read
becomes a `${…}` token named after it, as in an
[interpolated name](#interpolation):

| In code | Sent for validation as |
|---------|------------------------|
| `"promo_%s_shown".format(id)` (Kotlin), `"promo_%s_shown".formatted(id)`, `String.format(Locale.US, "promo_%s_shown", id)` (Java) | `promo_${id}_shown` |
| `String(format: "promo_%@_%ld", sheet.id, count)` (Swift) | `promo_${id}_${count}` |
| `[NSString stringWithFormat:@"promo_%@_shown", sheetId]` (Objective-C) | `promo_${sheetId}_shown` |
| `Events.PROMO.format(Events.HOME)`, with `PROMO = "promo_%s_shown"` and `HOME = "home"` | `promo_home_shown` |
| `Events.PREFIX + Events.SHOWN`, with `PREFIX = "screen_"` and `SHOWN = "shown"` | `screen_shown` |
| `"screen_" + name` | `screen_${name}` |

A **format** is filled in when its template reads as text (a literal or a
constant) and every conversion in it is a plain `%s` or `%d` (Kotlin, Java),
or `%@`, `%s`, `%d`, `%i` or `%u`, with `l`, `ll` and the other C length
modifiers on the integer ones (Swift, Objective-C). `%1$s` takes its argument
by position, and `%%` is a `%`. An argument that reads as text is written in;
for `%d` that must be a whole number. A number is written in only when it is a
whole number written as printf prints it: `0x10`, `010` or `1.50` would print
as `16`, `8` and `1.5`, so they leave the format dynamic. It stays dynamic (reason `format` in
[`--list`](#list-reasons)) with any other conversion, a flag, a width or a
precision (`%f`, `%x`, `%05d`, `%-10s`), with more or fewer arguments than the
conversions use, with `%1$s` and `%s` in one template, with an argument that is
a dictionary or `null`, with more than 50 combinations of arguments that are
several values, with an argument that is several values and fills two
conversions (`%1$s_%1$s`), and with a spread (`*args`, Swift's
`arguments:`). A format inside another one is not filled in: as an argument it
is one `${…}` token of the outer format, and as its template it leaves the
outer format dynamic. TypeScript has no printf, and Swift's `.format` is not
one: neither is filled in.

A **concatenation** with a string literal among its parts is read part by
part. One without a literal is read only when every part reads as text (a
constant, a filled-in format, a function that returns one string):
`Events.PREFIX + id` stays dynamic, since `+` over a value the scan cannot read
may be a sum, and so does one with a number or a boolean among its parts (a
number literal, or a local set to one). Two numbers before the first string
literal are a sum too (`1 + 2 + "x"` is `3x` in Java and TypeScript), and so
is a number next to a part there the scan cannot read (`count + 1 + "_items"`),
so that concatenation stays dynamic; after a string constant a number is joined
(`PREFIX + 1 + "_done"` is `step1_done`). Only a decimal integer or a short
fraction (`1.5`, `0.25`) is joined as it is written: a number literal the
runtime prints otherwise (`0x10`, `010`, `1.50`, `2.0`, `1e3`, `0.0001`), or a
local set to one, leaves a concatenation dynamic and an interpolation
(`${0x10}`) a hole; a format's `%s` joins a decimal integer only. A string constant that only looks like
a number (`VERSION = "2.0"`) is joined as it is.
Objective-C strings have no `+`.

A call the scan reads this way, or through a [conditional or a
local](#conditionals) or a `Bundle().apply { … }` [properties
argument](#config-file), for the first time can report findings the same code
did not report before: an `unknown_event` for a name that is now fully known,
a warning for a template, an `unknown_field` for a property key. Under the
[new-findings gate](#new-findings) both sides of the change are scanned by the
same version, so only what the change brings in fails it. A
[baseline](#baseline) written by an earlier version does not hold them, since
an entry is keyed by what the call sends, and its entries for those calls
(sent with the value unknown) are reported as not seen. After upgrading, write
the baseline again with `--write-baseline`, or fix the findings and drop the
stale entries with `--prune-baseline`.

## Interpolated names become properties {#interpolation}

A name built with string interpolation is not a typo. The literal part is still
checked:

| Language | In code | Sent for validation as |
|----------|---------|------------------------|
| Swift | `"promo_sheet_\(sheetId)_shown"` | `promo_sheet_${sheetId}_shown` |
| Kotlin | `"promo_sheet_${sheetId}_shown"`, `"promo_sheet_$sheetId" + "_shown"` | `promo_sheet_${sheetId}_shown` |
| TypeScript / JavaScript | `` `promo_sheet_${sheetId}_shown` `` | `promo_sheet_${sheetId}_shown` |
| Kotlin / Java, through a [format](#formats) | `"promo_sheet_%s_shown".format(sheetId)` | `promo_sheet_${sheetId}_shown` |

Each interpolation becomes a `${…}` token, the same placeholder syntax the plan
uses for [properties](../use/variables-and-templates.md#use-placeholders-in-event-values).
The name is then matched against plan names that have tokens in the same
places. A token matches a token whatever its property is called, so
`promo_sheet_${sheetId}_shown` in code matches `promo_sheet_${sheet_id}_shown` in
the plan. The value behind the token is unknown at scan time, so it is treated
as dynamic.

An interpolation that reads as one constant is written in instead of a token:
a constant or enum case, a Kotlin or Java constant named inside its own type,
or a [local set to a constant](#conditionals). So `"${HOME}_tapped"` inside
the type that declares `HOME = "home"` is sent as `home_tapped`. A local or a
conditional with several values stays a token.

A name the scanner cannot read at all (a variable, a parameter, a call of a
function it does not read) is dynamic. Such a call is counted but cannot be
matched to an event.

## What it reports {#findings}

Each finding has a **code**. Select on the code in scripts, never on the
message text.

| Code | Severity | Meaning |
|------|----------|---------|
| `unknown_event_type` | error | The config names an event type the plan does not have. |
| `unknown_event` | error, or warning with holes | No event in the plan has this identity or name. An error when the identity is fully literal, a warning when part of it is only known at runtime. An identity of holes alone gets no finding (see [Structured events and flat names](#identity)). |
| `deprecated_event` | warning, or error when archived | The event is `deprecated`: new code should send its successor. An `archived` event is an error. |
| `unknown_field` | warning | A field, or a key of a literal `properties` dictionary, that the event type does not define and that is not one of the event's typed properties. |
| `missing_required_field` | error | A required field, or a property the event's list marks required, is missing. **Payload mode only**: a static call may set the field somewhere the scanner cannot see. |
| `wrong_type` | error | A property's value has a different JSON type than the plan gives it, for example the string `"3"` for a `number`. |
| `value_not_allowed` | error | A literal value is outside what the plan allows: the field's enum options, the documented values of the property the field refers to, or the field's contract regex or min/max. |
| `dynamic_value` | info or warning, and only with `--strict` | A value the scanner could not read, or an event name that is only partly known. It is listed so you can see what was not checked. The validator reports it as `info`; the CLI adds a `warning` for a value the validator did not already note. |
| `too_dynamic` | info | The identity has more than 10 holes, too many to match against the plan. The call is not matched to an event. |
| `policy_violation` | error or warning | The call breaks a plan rule an installed extension adds, for example an organization's [plan governance](../enterprise/governance.md) policy in the Enterprise edition. `rule` names the rule (`naming.event`, `forbidden_field`, …), as in the [validate API](./agent-api-guide.md#plan-validation), and every report shows it: the text listing prints `policy_violation@naming.event`, the name a [marker](#suppress) waives that one rule by. Community reports none. |
| `oversize_value` | warning | A name, event type, field or property was over the validator's size limits. The CLI sent the value as `null` (or dropped the key) instead of failing the batch. Raised by the CLI. |
| `no_verdict` | error | The CLI sent the item but the validator returned no verdict for it. Raised by the CLI, never by the server. It cannot be [suppressed](#suppress). |
| `name_characters` | warning | An event name, field key or property key has a non-ASCII character, whitespace or a quote. Raised by the CLI, only with a [`lint:` section](#lint). |
| `name_pattern` | warning | An event name does not match `name_pattern`, or a key does not match `key_pattern`. Raised by the CLI, only with a [`lint:` section](#lint). |
| `duplicate_constant` | warning | The name or key is read from a constant that holds the same value as another constant of the same object. Raised by the CLI, only with a [`lint:` section](#lint). |

Two more codes are about [`tripl-check-ignore` markers](#suppress), not about a
call. The CLI raises them and they do not fail the run, unless
[`--strict-suppressions`](#strict-suppressions) asks them to. They are the rule
(`ruleId`) of a SARIF result and the `check_name` of a Code Quality issue
(`tripl/invalid_suppression`). The text listing has a line for each instead
(`Suppression ignored:` and `Unused suppression:`), and the JSON document's
`suppressions` gives each marker's `problem` and `used` rather than a code:

| Code | Severity | Meaning |
|------|----------|---------|
| `invalid_suppression` | warning | A marker names no code, names `no_verdict`, or gives no reason. It suppresses nothing. |
| `unused_suppression` | info | A valid marker covers no finding with a code it lists in this run: the call was fixed, or the code is misspelled. |

**Typed properties.** A key of `properties` is also checked against the
event's typed properties. These are the keys of the event's JSON field
templates.

- **Nested objects.** A nested object is matched by dotted path, so
  `{"cart": {"total": 1}}` checks `cart.total`.
- **The JSON field's name.** The properties may be sent under the JSON field's
  own name, as `{"properties": {...}}`, or at the top level. Either shape also
  fills the dotted keys of the event name rule (`{properties.screen}`).
- **Allowed values.** A property's allowed values are checked the same way a
  field's are.

A `null` (dynamic) value never produces `value_not_allowed` or
`missing_required_field`. An `info` finding does not change an item's status,
except with `--strict`, where it makes an otherwise clean item a warning.

## Lint names and keys without a plan {#lint}

Some mistakes pass every plan check once the plan has taken the names from the
warehouse: the plan then holds the wrong name too. A Cyrillic `а` inside a
Latin event name, a typographic `’` inside a property key, and two constants
with one value (one button logs another button's event) all look right in
review. The lint finds them with no plan and no server. It is off until the
check config has a `lint:` section:

```yaml
# .tripl/check.yml
lint:
  characters: true                    # the default
  duplicates: true                    # the default
  name_pattern: "[a-z][a-z0-9_]*"     # optional
  key_pattern: "[a-z][a-z0-9_]*"      # optional
```

A bare `lint:` turns on `characters` and `duplicates`. Quote a pattern: in
YAML an unquoted `[a-z]…` is a list.

| Key | Meaning |
|-----|---------|
| `characters` | `true` or `false`. Flags an event name, field key or property key with a non-ASCII character, whitespace, or a straight quote (`"`, `'`, `` ` ``). Code `name_characters`. A runtime part of a name (`${id}`) is not read; the text around it is. |
| `duplicates` | `true` or `false`. Flags a call whose event name or property key is read from a constant that holds the same value as another constant of the same type or object, as `Events.SHARE_TAP = "save_tap"` next to `Events.SAVE_TAP = "save_tap"`. Code `duplicate_constant`. Only constants some tracking call reads a name or key from count, so an unrelated constant with the same value is never flagged. An object is its name in one file: two feature modules that each declare an `object Events` have two objects, and a type split over several files (a Swift `extension`) is compared one file at a time. A constant declared at file scope (a Kotlin top-level `const val`, a Swift top-level `let`, a TypeScript module-level `export const`, an Objective-C `NSString *const` or `#define`) has its file as its object: two such constants in one file with one value are compared, and two in different files are not. A reference that may name several declarations (a Swift `.home` with a `home` in several types) reads none of them. Every call that reads one of the duplicated constants gets the finding. |
| `name_pattern` | Optional. A regular expression (Python syntax) that must match the **whole** event name. Code `name_pattern`. A name with a runtime part (`promo_${id}_shown`) is not matched, because only the plan's name rule can say what fills it. |
| `key_pattern` | Optional. The same, for every field key and property key. Code `name_pattern`, with the key as the finding's field. |

The lint reads the keys the code or the data supplies: the property keys of a
call's dictionary, and in a payload run the field keys of each captured event.
A static run's field keys are the plan fields the call spec names
(`field:screen`, `args:`), written once in this file, so the lint does not
report them on every call site that passes one.

An unknown key, a value that is not `true` or `false`, or a pattern that is
not a valid regular expression is a config error (exit 2).

Each lint finding is a `warning`, so it fails the run only with `--strict`,
like `oversize_value`. There is no setting to make it an error. The findings
come with the plan's own, in a static run and in a [payload run](#modes) that
finds a check config (the character and pattern rules: a captured event has
no constants). A finding on a key names the key as its field. Lint findings
are [suppressed](#suppress), fingerprinted, [baselined](#baseline) and
[gated](#new-findings) like any other: under a gate, a constant edited into a
duplicate makes the calls that read it new, even in files the change did not
touch. A message writes a name with escapes for anything outside ASCII, so
the letter at fault shows as `\u0430` instead of looking like `a`.

[`tripl check --list`](#list) shows the lint's findings under each call and
counts them, with no URL and no key, and still exits 0.

## Suppress a finding {#suppress}

Sometimes a call is wrong on purpose: a debug-only event that never reaches
production, or a field the plan will gain next week. Put a
`tripl-check-ignore` comment at the call and give a reason:

```kotlin
// tripl-check-ignore[unknown_event] -- debug-only event, stripped from release builds (APP-12)
analytics.track("debug_tap", mapOf("screen" to "home"))
```

The finding no longer fails the run. JSON, SARIF, Code Quality and JUnit still
report it, marked as suppressed and with the reason; the text listing counts
it in its summary (`; 1 finding suppressed`) instead of listing it. The marker
reads the same in Swift, Objective-C, Kotlin, Java and TypeScript or
JavaScript:

```
tripl-check-ignore[<target>(,<target>)*] -- <reason>
<target> is <code>, <code>:<field>, <code>@<rule> or <code>@<rule>:<field>
```

- **Codes.** Each is a finding code (`unknown_event`), or a code and a field
  (`value_not_allowed:plan`) to waive it on that field only. Codes are not
  checked against a list: a misspelled one waives nothing and shows as unused.
- **Rules.** A policy reports every rule it has under the one code
  `policy_violation`, so `policy_violation` alone waives all of them on the
  call. Add `@` and the rule to waive one and keep the others failing:
  `policy_violation@naming.event`, or with a field too,
  `policy_violation@forbidden_field:email`. The rule is written as the report
  prints it, right after the code. A rule the call does not break waives
  nothing and shows as unused. A rule cannot hold a space, `,`, `:`, `@` or
  `]`: a marker with one of those in its rule, or with nothing after the `@`,
  suppresses nothing, and the job log says it names a rule it cannot read. A
  policy rule whose own name holds one of them can only be waived with
  `policy_violation` alone.
- **Reason.** Everything after `--` to the end of the comment line (or to
  `*/`). It must contain a letter or a digit. JSON, SARIF, Code Quality and
  JUnit show it with the finding.
- **Comment forms.** Any `//`, `///`, `/* */` or `/** * */` comment, and JSX's
  `{/* */}`. The keyword must begin a comment line: right after `//`, `/*` or a
  block comment's leading `*`. A comment that mentions it mid-sentence
  (`// TODO tripl-check-ignore…`) is not a marker. Text inside a string, a
  template literal or a regular expression is never read.

**Which calls it covers.**

- Every matched call whose lines contain the marker's line, from the callee to
  the closing parenthesis, builder-chain links (`.label(…)`) included. A
  trailing comment covers the call on its line:

  ```swift
  tracker.track(name: "Cart", props: p)  // tripl-check-ignore[unknown_field:ab_variant] -- experiment field, plan entry pending
  ```

- When the marker is the first thing on its line, also every call that starts
  on the next line holding code. Blank lines and comment-only lines in between
  are skipped:

  ```objc
  /* tripl-check-ignore[deprecated_event] -- legacy screen, removed in 5.0 */
  [Tracker trackWithCategory:@"cart" action:@"old"];
  ```

  ```tsx
  {/* tripl-check-ignore[value_not_allowed:plan] -- value mapped by the ingestion proxy */}
  <Button onClick={() => track("buy", { plan: p })} />
  ```

A covered call is waived on every item it expands into (a name function that
returns several names, for example).

**A marker without a reason suppresses nothing.** Nor does one that names no
code, has a rule it cannot read after an `@`, or names `no_verdict`, which cannot be suppressed because nothing was
decided about the call. The finding fails the run as usual, so the required
reason is enforced by the check itself, and the marker is reported as
`invalid_suppression`:

```
Suppression ignored: app/src/Debug.kt:7 tripl-check-ignore needs "-- <reason>".
```

A malformed marker is never a usage error (exit 2) and never removes a report.

**An unused marker** covers no finding with a code it lists in this run. Two
markers on one call (one above it, one trailing) that list the same code are
both used. An unused marker is listed as
`unused_suppression` and does not fail the run, with `--strict` either:

```
Unused suppression: app/src/Old.kt:3 tripl-check-ignore[unknown_event] matched no finding.
```

A suppression changes only whether the run fails. A result's `status` and the
summary counts stay the plan's verdict. Payload mode reads no source, so it has
no markers. To review every marker in the code without a run,
[`tripl check --list`](#list-suppressions) shows each one on the call it covers. One known limitation: in a JSX file, element text that looks like a
comment (`<p>// tripl-check-ignore…</p>`) is read as one.

### Keep markers clean {#strict-suppressions}

For a team that wants its markers kept clean: with `--strict-suppressions`, a
malformed marker and an unused one fail the run (exit 1), and a last line says
so:

```
Unused suppression: app/src/Old.kt:3 tripl-check-ignore[unknown_event] matched no finding.
1 suppression marker fails the run (--strict-suppressions).
```

Unused is decided by this run alone, so give the flag to the run whose other
flags are the ones your merge check uses:

- **The plan.** A marker is weighed against the plan the run checks:
  `--branch` and `--revision` can give a call another verdict, so a marker
  used against one plan can be unused against another.
- **`dynamic_value`.** Only `--strict` raises that finding, so without
  `--strict` a marker that names it is never counted unused.
- **A call nothing was decided about.** A marker on a call that got no verdict,
  or that the scan could read nothing of, is not counted unused: the run had
  no way to use it.
- **The gate.** With `--new-from-rev` or `--new-from-patch`, only a marker in a
  file the change touches fails the run, the same files the listing names
  marker problems in. When the gate counts every call as changed (a diff that
  names a file this checkout does not have, a check root inside a moved
  submodule or one git does not track, a file it cannot rebuild), every file
  is in the change, and so is every marker.
- **No call at all.** With `--allow-empty`, a run that matched no call still
  reads the markers in the files it scanned, and each one is unused: the flag
  turns that run's exit 0 into exit 1 until they are removed.
- **A marker shown as an example.** A comment line that starts with the
  keyword is a marker, a doc comment that teaches the grammar included
  (`/// tripl-check-ignore[unknown_event] -- debug menu only`), and an unused
  or malformed marker cannot itself be waived. Put the example mid-sentence
  or in backticks, so the line does not start with the keyword.

The JSON document gains `summary.failing_suppressions` and a `fails` on each
`suppressions` entry, and the [Markdown summary](#summary) names the markers
that fail. SARIF, Code Quality and JUnit are the same with and without the
flag. `--write-baseline` ignores it: that run records findings and exits 0,
a baseline holds no marker, and its JSON has no `failing_suppressions`.
`--payloads` and `--list` refuse it (exit 2): neither reads a marker to judge.

## Gate on the change {#new-findings}

A repository that adopts `tripl check` late has legacy findings, and a plan
edit on main can turn a call nobody touched into an error. Neither should
block a merge request that did not cause it. With a gate, only the findings
that are **new in this change** fail the run:

```bash
tripl check --new-from-rev "$(git merge-base origin/main HEAD)"   # git: the change since that commit
git diff -M "$BASE" > change.diff          # or hg diff --git, svn diff --git, git format-patch
tripl check --new-from-patch change.diff   # needs no git
```

`--new-from-rev REF` asks git for the diff from the commit `REF` to the working
tree. The clone needs that one commit, not the history between
(`git fetch --no-tags --depth=1 origin REF`). `--new-from-patch FILE` reads the
same diff from a file, or from stdin with `-`, in **git's format only**: a
`diff --git` header on every file, with any of git's prefixes (`a/`/`b/`, the
mnemonic `c/`/`w/` and the like, or none) and any context size. Every VCS can
write one: `hg diff --git`, `svn diff --git`, `git format-patch` (a series, a
pull request's `.patch`, each change undone in turn), and for two plain trees
`git diff --no-index BASE_DIR .` run in the checkout (it exits 1 when they
differ). A plain `diff -u` or `diff -ruN`, Subversion's own format or `Only in`
lines are refused (exit 2): their paths and their missing sides cannot be read
reliably, and the gate does not guess. Pass `-M` to `git diff` so a renamed
file reads as a rename. Neither flag reads a CI variable.

**Where a patch's paths start.** At the repository root (the directory that
holds `.git`) when the check root is in a repository, as git writes them;
outside one, at the directory `tripl check` runs in, the way `git apply`
reads a patch. A path that leaves that directory (`../`), or that the patch
leaves in the tree and the checkout does not have, maps onto nothing (see
below).

**What is new.** The gate compares what each call **sends**, not its lines.
It rebuilds the tree as it was at the base by undoing the diff's hunks, scans
it with the same CLI and the same check configuration, and compares the items
of the two scans as multisets: an item is new or changed when the base has
fewer items that send the same thing (event type, name, field values, what
was only known at runtime, and which codes its valid `tripl-check-ignore`
markers waive) through the same function, in any file. The function is the
name the call ends in (or the Objective-C selector), not the receiver as
written, so dropping `self.` or `this.`, renaming the receiver or importing
a qualified name calls the same thing. The name of a placeholder in an
interpolated value is not part of it either (`promo_\(sheetId)_opened` and
`promo_\(id)_opened` are the same), while its text and the number and place
of its holes are. Nor is the order of named arguments or object keys, nor
the file: a call moved to another file sends what it sent. When the tree has more copies than the base, the ones in files the
change left alone are the old ones. The base is read by the scan's own rules:
what `exclude:` prunes, the 2 MB size limit (on the base's own bytes, line
ends included) and markers apply to it as they do to the checkout, and a
call in a file today's scan does not read (too large, unreadable) is not
compared: a copy of it pasted elsewhere is new. So:

- **new in the change:** a new call; an edited call; a copy of a call pasted
  anywhere; a call whose values changed through a constant in another file
  or an `enums:` file the change edited, or added (a second constant of the
  same name makes the value unknown, and that is a change too); a call whose
  marker the change removed, broke (no reason, a misspelled code) or added
  (its other findings then count as well); a pasted copy of a marked call
  that carries no marker; in `--new-from-rev`, every call in a file git does
  not track (generated code, a file not added yet), and every call that reads
  a constant from one;
- **not new:** a legacy finding at a call the change left alone; a call that
  was only moved, to another file too (a function pulled out into a new
  file, a file renamed and rewritten past git's rename detection), or
  reformatted, or whose named arguments were reordered, or whose marker's
  reason was reworded; a call deleted in one file and the same call added in
  another (the same thing is sent); a finding that appears only because
  `.tripl/check.yml` changed (both scans read today's configuration).

When the diff touches no file the scan reads (under `sources:` or `enums:`,
minus `exclude:`), nothing is scanned twice and nothing is new.

**A plan branch.** With `--branch`, the branch's own edits can fail a call
the change left alone, for example an event the branch archives. Those calls
are validated against main too, in one more batch: a finding main does not
have, or has at a lower severity, was caused by the branch, and it is new
(`cause: "plan_branch"` in JSON). Main has the same finding when it has the
same code for the same field, worded however it is: an event the branch
un-archives (main's error, the branch's warning that it is deprecated) is
main's finding, milder. A `value_not_allowed` is the same finding only when
both reject the value the same way: by the list of allowed values, a
pattern, a minimum, a maximum, or a variable's values. So a value the branch
rejects by a pattern where main rejects it by its list is the branch's, while
one both reject by the list, the branch's longer by a value, is not. A
`policy_violation` of a rule main's policy did
not report on the call counts as one main does not have. When
the instance [merges the branch with current main](#plan-branch-merged) (JSON
`plan_branch.merged_with_main.used: true`), what main changed after the branch
opened is in both verdicts and is never counted as the branch's. When it does
not (an [older instance](#plan-branch-merged), or a branch checked as it
stands), the branch's verdicts come from its copy of main, so an event or
value main gained after the branch opened fails on the branch, passes on main,
and is counted as the branch's; the run prints why the branch was not merged,
and "Update from main" on the branch clears it.

**What it changes.** The exit code, the text listing (only what is new or
fails, with a `Gate:` line counting the rest; a marker problem is listed only
in a file the change touched) and the gate fields of [JSON](#output) and SARIF
(`properties.inChange` on each result, `properties.gate` on the run, and no
`baselineState`). Code Quality and JUnit list every finding with and without
a gate, because GitLab works out what a merge request adds by comparing them
with the default branch's reports. So under a gate JUnit can show more failed
cases than the exit code counts. A result's `status` stays the plan's
verdict, and a [suppressed](#suppress) finding never fails, new or not.

```
Gate: changes since 1a2b3c4d5e6f (5 files, 3 call sites new or changed). 1 call site fails the run; 41 errors and 12 warnings are not new in this change.
Plan branch checkout-v2: 0 findings caused by the branch (2 call sites also checked against main).
```

**Edge cases.**

The gate **fails closed**: what it cannot rebuild counts as changed, never
as untouched, and a `Gate:` line (and the JSON `gate`) says so.

- A file whose diff does not fit it, a binary one, or one a patch deletes
  that is still there cannot be rebuilt: every call in it counts as changed
  (`Gate: the diff cannot rebuild … as it was`, JSON `unreconstructable`).
  A patch whose hunks do not fit a file it names outside the scan is not a
  patch of this checkout: every call counts as changed. (A file git's own
  diff deletes that is still on disk, untracked by the change, is compared
  with its base like any other.)
- A file the diff deletes whose base cannot be rebuilt may have defined
  constants other calls read: every call counts as changed.
- A path the diff names that is not a regular file (a link to a FIFO or a
  device) is not read: it cannot be rebuilt.
- A hunk with fewer lines than its `@@` header counts (a patch cut short, or
  edited by hand) is refused, as `git apply` refuses it: the run stops with a
  usage error (exit 2) rather than treat the lines cut off as old.
- A scanned file that is a symlink changes with the file it points at,
  wherever that file sits, under `exclude:` or outside `sources:`. When the
  change moves any symlink, every scanned file read through a link counts as
  changed, because where a chain of links led at the base is not known. A
  link's hunks are checked against where the link points, not what it
  reads: pointing a link the scan does not read elsewhere changes nothing else.
- A submodule the change moves (a new commit, or tracked edits in it) counts
  as changed as a whole, every call in it (it is listed with a trailing `/`):
  the diff names its commit, not its files. An untracked file in it does not
  move it.
- A patch that names a file this checkout does not have (a patch of another
  tree, or with paths that start somewhere else) makes **every** call count as
  changed (`Gate: the diff names …, which this checkout does not have`, JSON
  `unmapped`).
- Line ends are compared with CRLF and LF read alike, so a checkout with
  `core.autocrlf` or `eol=crlf` fits the LF diff git prints.
- With `--new-from-rev`, a file the scan reads that git does not track, ignored
  or not, has no base: every call in it is new, and so is every call that
  reads a constant from it (`Gate: git does not track …`, JSON `untracked`).
  Keep generated sources out with `exclude:`, or accept that their calls
  always count.
- A `--new-from-patch` diff is all the gate knows: it must cover every change
  between the base and the checkout. A file generated in the checkout and not
  in the base, or not in the patch, is read as unchanged; put generated
  sources in `exclude:`, or generate them in the base as well.
- An empty `REF` (`--new-from-rev ""`) gates nothing and prints
  `--new-from-rev is empty: every finding counts.` on stderr, so one job line
  can serve merge request pipelines, where the base variable is set, and the
  default branch, where it is empty. An empty patch file is a change with
  nothing new.
- `no_verdict` fails the run whatever the gate says: nothing was decided.
- `--new-from-rev` and `--new-from-patch` are mutually exclusive, and both
  are refused with `--list` and `--payloads` (a captured event has no source
  to compare; a [baseline](#baseline) gates those).

- With `--new-from-rev`, a file git is told not to look at
  (`git update-index --assume-unchanged` or `--skip-worktree`) is not in git's
  diff, so the gate compares it with what git has itself, a symlink by where
  it points: one that differs, or that git cannot read, counts as changed
  throughout, every call in it. Those are listed as files the diff cannot
  rebuild (JSON `unreconstructable`), and stderr says why
  (`Gate: git is told not to look at …`), with the command that clears the
  mark so the file is compared call by call. One marked assume-unchanged that
  is gone from disk is deleted, like any file the diff deletes: its calls and
  constants are compared with what git has. A skip-worktree file that is not
  on disk (a sparse checkout) is not part of the change.
- With `--new-from-rev` on a filesystem that tells case apart, the gate runs
  git with `core.ignorecase=false`, whatever the repository says, so a new file
  whose name differs from a tracked one's only in case is untracked, and new.

**Known limits.** The gate reads the change from git's diff, so what git
leaves out of the diff it does not see: a clean filter in `.gitattributes`
(`filter=…`, other than git-lfs) diffs what the filter makes of the file, not
the file, so an edit the filter hides reads as unchanged.

**When git cannot answer** the run stops with exit 2 before any request: git
is not installed (use the `ghcr.io/tripl-io/tripl-cli` image, which ships it,
or `--new-from-patch`), the directory is not a git checkout, the commit is not
in the clone (the message says how to fetch it: by SHA, as `origin/<branch>` for a branch, or with more history for a name like `HEAD^1`), git took longer than
60 seconds, or git refuses the repository because another user owns it
("detected dubious ownership", typical for a checkout mounted into a container
running as another uid). The CLI never works around that last one: the
message names the command that marks the checkout safe,
`git config --global --add safe.directory "<dir>"`, or run the container as the
checkout's owner (`docker run -u "$(id -u):$(id -g)" …`).

## Pin the plan {#pin}

By default a check follows the live plan. That is what you want while the plan
and the code change together, and it has a cost: when someone archives an
event, every open merge request that sends it goes red, and a pipeline you
re-run next month can give another answer than it gave today.

To pin the check, name a plan revision in the config:

```yaml
project: my-app
revision: 0a1b2c3d-0000-4000-8000-00000000beef
```

A revision is a stored copy of the whole plan. Take one on the project's
History page (or with `POST /projects/{slug}/revisions`) and copy its id.
[`tripl plan revisions`](../run/cli.md#tripl-plan-revisions) lists the ones a
project already has, id first:

```bash
tripl plan revisions --project my-app
```

Every run then validates against that copy, and says so:

```text
2 call sites in 1 file: 2 ok, 0 warnings, 0 errors.
Plan: revision 0a1b2c3d-0000-4000-8000-00000000beef (hash abababababab, taken 2026-11-20T09:00:00Z).
```

Moving to a newer plan is a commit of its own: take a revision, change the id,
and review what the check now says. To see that before you commit it, run
`tripl check --revision NEW_ID`, or `tripl check --revision live` for the live
plan.

A revision holds the event types with their fields and contracts, the events,
the variables and their per-event overrides. Two things are not in it and are
always today's: an event type's naming rule, which belongs to its scan config,
and the policy rules of an installed extension.

A pinned run is refused with a plan branch (`branch`, `branch_if_exists`,
`--branch` or `--branch-if-exists`) and with `--coverage`, which reads the live
plan. A branch named only by the `TRIPL_PLAN_BRANCH` environment variable is
ignored instead, with a line on stderr, so a variable exported for a whole
pipeline does not fail the pinned job. An instance too old to pin fails the
run instead of answering from the live plan.

## Summarise a change {#summary}

A reviewer wants to know what a code change does to the analytics. With a
gate, `--format markdown` (or `--report markdown=PATH`) writes that as a note:

```bash
tripl check --new-from-rev "$(git merge-base origin/main HEAD)" --report markdown=tripl-check.md
```

```markdown
### tripl check: analytics changes

Project `demo`.

Compared with the base of the patch `change.patch`.

**2 events added, 1 changed, 1 removed.**

| Change | Event type | Event | In the plan | Details |
|--------|------------|-------|-------------|---------|
| Added | `legacy` | `brand_new` | **no** | `Sources/New.swift:3` |
| Added | `legacy` | `trial_started` | yes | `Sources/New.swift:2` |
| Changed | `se` | `home:open:card` | yes | now sends `value` |
| Removed | `se` | `map:open:x` | **no** | was at `Sources/Legacy.swift:3` |

**Check failed:** 5 call sites, 4 ok, 0 warnings, 1 error, 1 call failing the run.
- `Sources/New.swift:3` error `unknown_event`: no such event
```

The table compares what the base tree and the working tree send, event by
event. An event is its event type and the identity the plan matched the call
by, or the name as the call spells it.

- **Added**: no call at the base sent the event, and one does now.
- **Removed**: a call at the base sent it, and none does now.
- **Changed**: calls on both sides send it, and the field and property keys
  they send differ. Values are not compared.
- **In the plan** says whether the plan has the event. An added event the plan
  does not have is also an `unknown_event` error below the table.

A call that only moved, to another file too, changes nothing. A call whose
event the scan could not read is counted under the table, once even when
both trees send it, and not compared. The **Check** line counts every call
site, those nothing was read from as `only known at runtime`, as the text
output does.
The table shows at most 50 events and the list at most 20 findings. To name a
removed event, the run validates the calls the change removed as well: one
more request, to the same plan.

Without a gate (or with an empty `--new-from-rev ""`) there is no base, and
the note holds the check result alone. When the base cannot be rebuilt from
the change (a patch of another tree, say), the note says so and has no table.

The CLI writes the file and posts nothing. To put it on a GitLab merge
request, post it with a token that has the `api` scope:

```yaml
script:
  - tripl check --new-from-rev "$CI_MERGE_REQUEST_DIFF_BASE_SHA" --report markdown=tripl-check.md || status=$?
  - 'curl --fail --request POST --header "PRIVATE-TOKEN: $TRIPL_NOTE_TOKEN" --form "body=<tripl-check.md" "$CI_API_V4_URL/projects/$CI_PROJECT_ID/merge_requests/$CI_MERGE_REQUEST_IID/notes"'
  - exit ${status:-0}
```

On GitHub, `gh pr comment "$PR" --body-file tripl-check.md` does the same.

## Baseline {#baseline}

The [gate](#new-findings) needs a diff base, and some runs have none: a
pipeline on the default branch, a nightly schedule (the plan changes in
tripl, not in git, so a call nobody touched can turn into an error
overnight), and `--payloads` (captured events have no source to diff). A
baseline is a file you commit that lists the findings the repository already
has. With `--baseline FILE`, only the findings the file does not hold fail
the run:

```bash
tripl check --write-baseline .tripl/check-baseline.json   # once: record what is there today
git add .tripl/check-baseline.json && git commit -m "chore: tripl check baseline"
tripl check --baseline .tripl/check-baseline.json         # in CI: fail only on what is not in it
```

**Which one to use.**

- A [marker](#suppress) is for one call that is wrong on purpose, with a
  reason, for good.
- The [gate](#new-findings) is for a merge request: what the change brought
  in fails, whatever the repository had before.
- A baseline is for the legacy findings a repository adopts `tripl check`
  with, on the runs the gate cannot cover: the default branch, a schedule,
  `--payloads`. It should shrink over time, and never grow by itself.

**What it holds.** An entry is a finding without its place: the call it is
on, by what the call sends, the same key the gate compares (callee, event
type, name, field values, what was only known at runtime; never the line or
the file), plus the finding's code and field, the rule of a
`policy_violation`, the most severe severity seen and how many there were. So:

- a call moved to another line or file, or reformatted, stays in the
  baseline;
- a copy of a baselined call pasted anywhere is new once there are more of
  them than the entry's count;
- an edited call is new: it sends something else;
- a finding more severe than its entry (a warning that became an error) is
  new;
- a `policy_violation` is held only by an entry of its own rule (the entry's
  `rule` key, written only for a finding that has one): a call baselined for
  `naming.event` fails once it also breaks `forbidden_field`, and
  [waiving one rule](#suppress) with a marker does not pass its entry on to
  another rule. A baseline written by a tripl that did not record the rule
  has no `rule` keys; such an entry holds a `policy_violation` of any rule on
  its call, as it did then, until you rewrite the file with
  `--write-baseline`;
- a finding a [marker](#suppress) suppresses is not written and takes up no
  count, and `no_verdict` is never baselined: nothing was decided about the
  call.

**Captured events** (`--payloads`) are baselined differently, because what
varies between two captures is runtime data, not code:

- An event is keyed on its `event_type`, `name` and `fields` as they are, and
  on the **names** of its `properties`, never their values: the same event
  captured again with another timestamp or session ID stays in the baseline,
  while a property added or removed makes it new.
- An entry is matched by **presence**, not by count: how many times a test
  run fired an event is not compared, so an entry holds every finding of its
  event, code and field. Its `count` is what was seen when the file was
  written, for a reader only. `--prune-baseline` drops an entry this run did
  not see at all, and never lowers a count.

`--write-baseline FILE` runs the check as usual, writes every finding that
fails it to `FILE` (an error, or anything with `--strict`; a suppressed one
and `no_verdict` aside), replacing what was there, and exits 0 unless an
item got no verdict. Write it with the same `--strict` as the check that
reads it. The file is JSON, written to diff cleanly in review: no timestamp,
entries sorted, one key per line, and the same findings always give the same
bytes. Each entry has an `example`, the item and one place it was at when the
file was written, for a reader; it is never compared:

```json
{
  "version": 1,
  "fingerprint_key": "triplCheck/v2",
  "project": "demo",
  "mode": "static",
  "cli_version": "1.4.0",
  "entries": [
    {
      "code": "unknown_event",
      "field": null,
      "severity": "error",
      "count": 2,
      "example": "legacy trial_ended at Sources/Paywall.swift:41",
      "key": ["logEvent", {"complete": false, "event_type": "legacy", "fields": {}, "name": "trial_ended", "properties": null}, true, [], [], []]
    }
  ]
}
```

A `--baseline` file that is missing, is not valid JSON, has another
`version` or `fingerprint_key` (written by a tripl that keys findings
differently), or was written for another project or mode (static or
`--payloads`) stops the run with exit 2 before any request, and any
`--report` file an earlier run left is removed: a file the CLI cannot use
must never read as one that holds nothing, or as one that holds everything.

**What it changes.** The exit code, the text listing (a call whose listed
findings the baseline all holds, and that does not fail the run, is counted
on a `Baseline:` line instead of listed; a listed finding the baseline holds
ends in `(in the baseline)`), and the baseline fields of [JSON](#output) and
SARIF. Code Quality and JUnit read the same with a baseline and without, as
with a gate. The line says what the file held, what fails and what the
baseline kept out of the listing:

```
Baseline: .tripl/check-baseline.json (57 findings in 41 entries). 1 call site fails the run; 38 errors and 4 warnings are in the baseline.
Baseline: 3 findings it holds were not seen in this run; --prune-baseline drops them.
```

**With a gate.** `--baseline` combines with `--new-from-rev` and
`--new-from-patch`: a finding fails only when it is new in the change **and**
not in the baseline. When there are more copies of a call than the entry's
count, the copies the change did not bring in take up the count first, so a
pasted copy is the one that fails. `--write-baseline` is refused with a gate
flag (exit 2): it records the whole run.

**Shrink it.** An entry no finding of this run matched is stale: the call
was fixed, deleted or changed. Stale findings never fail a run; the
`Baseline:` line and JSON's `baseline.stale` count them.
`--baseline FILE --prune-baseline` rewrites `FILE` without them, lowering an
entry's count (and its severity to the worst still seen) or dropping it,
and never adds one: a new finding still fails the run, and stays out of the
file. Nothing is written when nothing changed, nor when the run could not see
everything, because what it did not see would be dropped: the instance was
unavailable (exit 4), nothing was checked, a configured file was not read, or
an item got no verdict (`Baseline: … not pruned: …`). A run without
`--strict` keeps the `dynamic_value` entries of a baseline written with
`--strict`, and does not count them as stale: only `--strict` reports those
findings, so prune such a baseline with `--strict`. Run the prune by hand,
or in a separate maintenance job that commits the result through a merge
request, never in the check job itself: a gate that rewrites its own baseline
gates nothing.

- `--prune-baseline` needs `--baseline`, and `--write-baseline` is refused with
  `--baseline` or `--prune-baseline`. None of the three works with `--list`.
- A path to write that is a directory, a link, a special file or a
  `--report` path is refused (exit 2). The file is written through a
  temporary file, after the reports and before anything is printed, so a
  reader never sees half of it, and a report that cannot be written leaves it
  as it was.
- One baseline per project and mode: keep a separate file for `--payloads`.
- Writing the file with a newer tripl may change `cli_version` only; a tripl
  whose keys changed refuses an old file and asks for a new
  `--write-baseline`.

## Static and payload modes {#modes}

**Static** (`tripl check`) scans `sources` and validates each call it finds.
Findings point at the file and line of the call.

**Payload** (`tripl check --payloads FILE`) validates events that were actually
sent. `FILE` is NDJSON (one JSON object per line, blank lines ignored), a JSON
array of the same objects, or a single object. `--payloads -` reads standard
input:

```json
{"event_type": "se", "fields": {"category": "checkout", "action": "tap", "label": "pay_button"}, "properties": {"plan": "annual"}}
{"name": "promo_banner_shown", "properties": {"slot": "home"}}
{"event_type": "page", "fields": {"type": "paywall"}}
```

| Key | Meaning |
|-----|---------|
| `event_type` | Optional. The plan event type name. With it, `fields` are used to build the identity with the type's name rule. |
| `name` | Optional. The event name or identity, looked up across all types when `event_type` is absent. |
| `fields` | Plan field name to value: a string, number, boolean or `null`. Numbers and booleans are checked as their JSON text (`3`, `true`). |
| `properties` | Any other keys the event carried. They are checked as field names. |
| `ref` | Optional. Where the event came from, for whoever reads the file: the test, the screen or the step that sent it. It is never checked or sent, and two events that differ only in it are one. |

An event needs `event_type` or `name`. Any other key is a usage error (exit 2).
To write this file from your UI tests, through your own tracking facade or a
Snowplow tracker's plugin, and to check it in CI, see
[Check the events your UI tests send](../how-to/record-events-in-ui-tests.md).

A payload is a complete event, so a required field that is missing **is** an
error here (`missing_required_field`), and its values are never treated as
holes. In the example above, the third line
fails if `page` requires `id`. Payload mode needs no `sources`, `event_types` or
`enums`. It still reads `project` and `branch` from the config file if one is
present.

## List what the scan reads {#list}

`tripl check --list` scans your code exactly as `tripl check` does and shows
what it found. It needs no URL and no API key, and it sends nothing. Use it to
write `.tripl/check.yml`: run it after each change to the file.

Because it talks to no instance, it does not read the connection settings at
all: `--url`, `--api-key`, `--config`, `TRIPL_BASE_URL`, `TRIPL_API_KEY` and
the config file. A `TRIPL_BASE_URL` without `https://`, a config file that is
not valid TOML or a `--config` path that does not exist fails a `tripl check`
run that validates against the plan with exit 2, and does not stop this one.

```bash
tripl check --list
```

It prints three things:

- **Every call the config matches**, with what the scan read from it: the
  event name, each field and the properties, named as a call spec names them
  (a field called `name` is `field:name`). `?` is a value the scan did not
  read; under a call with one, an indented line says why. `not mapped:`
  names the arguments the call spec maps to no target. `(set)` after a value
  says the call spec gave it ([`set`](#fixed-values)), and `(compose)` that
  the spec built it from several arguments ([`compose`](#composed-fields)),
  rather than reading it from one argument. A `?` inside `{…}` is a
  dictionary entry the scan did not read. It gets no line: its reason is only
  in the JSON, under the dictionary's `entries`
  (`read.properties.entries.<key>.reason`).
- **The functions that forward their own parameter** into a tracking call.
- **The calls that look like tracking** but match no call spec.

When the code has `tripl-check-ignore` markers, it also shows
[which call each one covers](#list-suppressions).

The summary counts the calls: how many are fully read, how many are not sent
(no name or field read, so `tripl check` counts them as `dynamic`), and how
many are sent with a value not read. It counts the top-level values only (the
name, each field, the properties as a whole), so a call whose only `?` is a
dictionary entry is fully read. `--json` prints the same as one document,
the [`check --list` document](../run/cli.md#check---list-document). The CLI
page has [an example](../run/cli.md#tripl-check-list).

`--list` exits 0 whenever the scan ran, even when the reader closed the pipe
early (`| head`), and 2 for a config error. A stdout it cannot write at all
(a full disk, `> /dev/full`) is exit 1, with one line on stderr. It refuses
the flags it has no use for: `--report`, `--branch`, `--branch-if-exists`,
`--strict`, `--strict-suppressions`, `--allow-empty`, and a `--format` other
than `text` or `json`.

### Why a value is not read {#list-reasons}

Each value the scan did not read gets one reason. Some reasons point at your
config. For the others there is nothing to configure: the scan does not read
that kind of value yet.

| Reason | What it is | What to do |
|--------|------------|------------|
| `parameter` | A parameter of the function the call sits in. The value comes from the function's callers. | Add a call spec for the function, so its callers are read (see [Functions that forward their parameter](#list-forwarders)). |
| `parameter_property` | A property of such a parameter, like `action.event`. The value is set where that object is built. | Configure the call that builds the object (often a constructor), not this function's callers. |
| `unknown_constant` | A constant or enum case the scan could not resolve. A name that starts with an upper-case letter, or with `k` and one (`kFIREventSelectContent`), reads as a constant. A bare one that names a parameter of the function the call sits in reads `parameter` instead, and a path through such a parameter (`kEvent.name`) reads `parameter_property`; a Swift shorthand such as `.home` never does. A local of that name set to a constant is [read](#conditionals); any other local of that name does not make it `local`, because the local may be in a block that closed before the call. | Add its file to `enums:` or `sources:`. An enum case needs a string raw value. When a local of that name is in scope at the call, there is nothing to configure. |
| `ambiguous_constant` | A constant or enum case that resolves in several objects to different values, such as `.home` in two enums or `HOME` declared at file scope in two files, and the field the value goes to does not tell them apart. Plain `tripl check` sends it as dynamic and reports nothing new for it. | Name its type more fully (`Screen.HOME`, `AppEvents.Category.home`), or rename one of the constants. |
| `not_passed` | The call passes no name and no field value the scan can read: no argument or object key the call spec maps to one, only null ones, or an object argument that is not a literal. It is always reported on `name`. | Map the arguments that carry the name and the fields, in `positional:` or `args:`; the `not mapped:` line names the arguments no target takes. When they are mapped but passed as `null`, there is nothing to configure. When the reason line names an object argument that is not a literal (`read.object_argument` in the JSON), look at what it says the argument is. A parameter of the function around the call (`: parameter evt of send (line 1)`): the object is built by that function's callers, so add a call spec for the function with `object_arg:` (see [Functions that forward their parameter](#list-forwarders)). Anything else: configure the call that builds the object. |
| `wrong_shape` | A value of the wrong shape for its target, such as properties given as text. | Check which argument goes to `properties`. |
| `local` | A local variable of the function, declared before the call, that the scan does not read: see [Conditionals and locals](#conditionals) for the ones it does. | Nothing to configure. A `var` set once can become a `val` (`let`, `const`). |
| `format` | A printf-style format the scan does not fill in, such as `"promo_%.1f".format(ratio)` (see [Formats and concatenations](#formats) for the ones it does). The reason shows the template when the scan read it. A call binds tighter than an operator, so `prefix + y.format(z)` is a `concatenation` and `name ?: y.format(z)` a `conditional`. A comparison, a range or a word operator does the same, so `a < y.format(z)`, `a..y.format(z)` and Kotlin's `a to y.format(z)` are an `expression`; type arguments, as in `pick<String>(a).format(z)`, are no comparison. A word operator is any name between two operands in Kotlin, where it is an infix call such as `to` or `zip`, and `instanceof`, TypeScript's `in` or Swift's `is` elsewhere. `[NSString stringWithFormat:…]` is a format in Objective-C only: in Swift and TypeScript `[…]` is an array or dictionary literal, never a format. | Nothing to configure. |
| `concatenation` | Values joined with `+`, with no string literal among them and a part that is not a constant (`Events.PREFIX + id`, or a number), or with a part that is a dictionary or a choice between values (a function that returns one of several literals). | When a part is a constant in a file outside `sources:`, add the file to `enums:` or `sources:`. Otherwise nothing to configure. |
| `conditional` | A choice between values the scan does not read: an `if`, `when` or ternary with a branch that is not a constant (see [Conditionals and locals](#conditionals)), a `switch`, or a `?:` or `??` fallback. | Nothing to configure. |
| `function` | A call of a function the scan does not read. It reads one whose every `return` is a string literal, declared like `fun f(): String` or `fun f() = "…"` (Kotlin), `func f() -> String` (Swift), `String f()` (Java) or `function f(): string` (TypeScript). [Enum sources](#enum-sources) lists those it does not read, such as a TypeScript method or arrow function. | When the function is declared that way in a file outside `sources:`, add the file to `enums:` or `sources:`. Otherwise nothing to configure. |
| `expression` | Any other expression: a chained call, an operator, a subscript, a lambda. | Nothing to configure. |
| `variable` | A variable the scan does not follow: a property, a lambda parameter, a captured variable. | Nothing to configure. |

The function and the line a `parameter`, `parameter_property` or `local` reason
names come from reading the source, not from compiling it. They are a hint:
nothing `tripl check` sends or decides depends on them.

The scan knows a function by its declaration: a Kotlin `fun`, a Swift `func` or
`init`, a Java or C function, and a TypeScript `function`, method or named
arrow (`const track = (event: string) => …`). A TypeScript return type may be
an object or a function type (`Promise<{ ok: boolean }>`, `() => void`). A
lambda, a closure or an Objective-C method is not read as a function: a value
in one is explained from the named function around it, if there is one.

An expression body (`= …`, `=> …`) ends with its line, unless a bracket is
still open, the line ends in an operator, or the next line starts with `.`,
`?.`, `&&` or `||`. An operator here is one of `+`, `-`, `*`, `/`, `%`, `&`,
`|`, `^`, `&&`, `||`, `??`, `==`, `!=`, `===`, `!==`, `<=`, `>=`, `=`, `=>`,
`:`, `.` and `?.`; `<`, `>` and a postfix `++` or `--` are none. In Kotlin a
line that ends in `,`, `else` or the `)` of a brace-less `if (…)` goes on too,
and so does a next line that starts with `?:`, `else`, `catch` or `finally`,
but not one that starts with `+` or `-`: Kotlin reads that as a new
statement. In TypeScript a line that ends in `?` goes on too, and so does a
next line that starts with `?` or an operator other than `=` and `=>`; a `,`
at the body's level ends the body. In both languages, so does a `;`.

### Functions that forward their parameter {#list-forwarders}

A wrapper such as `fun track(event: String) { analytics.logEvent(event) }`
hides the event name from the scan. At the matched call, the name is only the
parameter `event`; it is written where `track` is called. `--list` names each
such function, the parameters it forwards, and how many calls of it it found
in the same file and elsewhere, matched or not. Add a call spec for the
function, and its calls are read:

```yaml
event_types:
  event:
    calls:
      - function: "analytics.logEvent"
        positional: [name, properties]
      - function: "track"          # the wrapper --list named
        positional: [name]
```

The calls are counted by name, in the function's own file and elsewhere,
leaving out those in its own body: a call of that name there is the tracking
call it forwards to, or the function calling itself. By name, so a call of
another function with the same name counts too, a tracking call named like it
included. Elsewhere, the line counts only the files in the function's own
language (`swift`, `objc`, `kotlin`, `java`, or `ts` with JavaScript), since a
function of the same name in another language is most likely another one; the
calls of that name in other languages are counted at the end of the line
(`2 calls named track in other languages, not counted`). Mixed code calls
across languages too: a Java call of a Kotlin wrapper, or an Objective-C call
of a Swift one, is among those. The JSON keeps the counts by name in every
language, and adds the narrowed ones (see the
[`check --list` document](../run/cli.md#check---list-document)). The
functions are listed by those the line counts, most unmatched calls first: in
their own file, then elsewhere in their own language.

A function can also pass its parameter on whole, as the object a tracking call
reads its name and fields from:

```ts
export function send(evt: StructuredEvent) {
  trackStructEvent(evt);
}
```

The call in it reads nothing (`name: not passed, object argument evt is not a
literal: parameter evt of send (line 1)`), and `--list` names `send` as
`forwards evt (#0) as the object argument`. The object is built where `send`
is called, so give `send` a call spec that reads its argument as the object:

```yaml
event_types:
  se:
    calls:
      - function: "trackStructEvent"
        object_arg: 0
        args: {category: category, action: action}
      - function: "send"           # the wrapper --list named
        object_arg: 0
        args: {category: category, action: action}
```

`object_arg:` reads an argument by its position, and only one written without
a label. Swift callers write `send(evt: […])` unless the parameter is declared
`_ evt`, and Kotlin callers may write `send(evt = …)`. Such a call is matched
by the call spec for `send` but its object is not read: it lists as
`name: not passed` with `not mapped: evt`. `--list` says so in the function's
row, before you add the spec:
`forwards evt (#0) as the object argument (object_arg does not read an argument labelled evt)`.
In Kotlin the calls that pass the argument by position are still read. In
Swift none is, so there is nothing to configure for that function, short of
declaring the parameter `_ evt`.

A function is listed this way also when the tracking call in it is otherwise
read, such as `function opened(props: Props) { track("opened", props) }`: the
name is in the function's body and only the object comes from its callers. A
call spec for `opened` then reads what the callers put in the object, not the
name. `tripl check` builds one item per matched call, so each caller then
gives a second item, with the fields from its object and no name, next to the
named one from the function's body: the event is not put together from the
two. Add that spec only when the callers' fields are worth checking on their
own.

Only a bare parameter counts, never a property of one (`evt.inner`). The
function is found the way a `parameter` reason is (see above), with the same
limits: an Objective-C method is not listed, and a parameter is still taken
for one after the function assigns it a new value, or inside a lambda whose
own parameter has its name.

A Swift `init` or a TypeScript `constructor` is listed under its type's name,
which is what its callers write (`ScreenView(screen: name)`,
`ScreenView.init(screen: name)`, `ScreenView.self.init(screen: name)`,
`new PageView(path)`), though the reason line
under the call, and `declared.function` in the JSON, still name it `init` or
`constructor`; `declared.type` in the JSON names the type. One in an anonymous
class is not listed. A call spec with `function: "ScreenView"` matches both
Swift spellings of the call (see [`function`](#config-keys)), so it is the one
spec to add. An implicit `.init(screen: name)` is a caller too when the type
is written right before it, as in `let view: ScreenView = .init(screen: name)`,
a parameter's default value, or the whole body of a computed property or a
function returning `ScreenView`; the same spec matches it. `self.init(…)` and
`super.init(…)` are no callers, and neither is an implicit `.init(…)` with no
type written there (`track(.init(screen: name))`, `return .init(…)`,
`view = .init(…)`): the scan does not infer it from another declaration.

### Calls that look like tracking {#list-tracking-like}

`--list` also shows the calls that no call spec matches but that look like
tracking, grouped by method: the callee's last segment, or an Objective-C
message's selector. Each group has a signal, strongest first:

- `constant`: an argument is an event-name constant, a constant whose path
  names an event (`wrap(Events.Name.Open)`). These groups come first, and the
  text shows all of them.
- `name`: the method's name says so. In Swift, Objective-C, Kotlin and Java
  it contains `event`, has a word that starts with `track`, or is `capture`,
  `screen`, `screenView`, `logScreenView` or `logPurchase`. TypeScript and
  JavaScript apps name much of their own code after events and trackers, so
  there the name has to say more. A React hook is read without its `use`
  first, for every rule below: `useTrackEvent` is listed as `trackEvent`
  would be, `useScreenView` as `screenView`, while `useEventRoster` and
  `useTrackBy` are not. The name is one of those five names, or:
  - its first word is `track` or `tracking` (`track`, `trackEvent`,
    `trackPageView`), but it is not Angular's `trackBy` (`trackById`,
    `TrackBy`);
  - its first word is `log`, `track`, `send`, `record`, `report` or `capture`,
    and a later word is `event` or `events` (`logEvent`, `sendEvent`,
    `logCustomEvent`);
  - its first word names a tracking SDK, as the `receiver` signal's vendors
    do, or is `ga`, `gtag` or `fbq`, and a later word is `track`, `tracking`,
    `event` or `events` (`amplitudeLogEvent`, `mixpanelTrack`, `gaEvent`,
    `fbqTrack`);
  - it is `event` called on a receiver (`gtag.event`, `ReactGA.event`), or a
    bare `event(…)` the file imports by that name from a module whose path
    has a tracking SDK's name for a word (`import { event } from "vue-gtag"`,
    `from "@/lib/gtag"`, `require("./analytics")`); any other bare `event(…)`
    is not listed;
  - it is Countly's `add_event`, spelled that way.

  So these are left out:
  query keys and links (`eventTypesKey`, `eventHref`), setters, getters and
  predicates (`setEvent`, `getTrackers`, `isEventType`), factories and
  renderers (`makeEvent`, `renderEventsPage`), words that only start with
  `track` (`trackerFieldError`), testing-library's `fireEvent`, a calendar's
  `addEvent`, and an event bus's `emitEvent`. A call on a tracking vendor's
  receiver can still be listed by the `receiver` signal.
- `receiver`: a tracking vendor's receiver (`analytics`, `tracker`,
  `amplitude`, `firebase` and the like) calls a tracking verb such as `log`,
  `track` or `send`.

These methods take event constants too, so they never give the `constant`
signal (their name or receiver can still give another one):

- the formats `format`, `formatted`, `stringWithFormat` and
  `localizedStringWithFormat`;
- the collection builders `listOf`, `setOf`, `arrayOf`, `mutableListOf`,
  `mutableSetOf`, `hashSetOf`, `linkedSetOf`, `sortedSetOf`, `arrayListOf`,
  `listOfNotNull`, `setOfNotNull`, `mapOf`, `mutableMapOf`, `hashMapOf`, `of`
  (`List.of`, `Map.of`, `EnumSet.of`) and `asList`, and `add`, `addAll`,
  `push`, `equals` and every method that starts with `put`;
- a test's assertions and matchers, and React's hooks: a method that starts
  with `expect`, `assert`, `XCTAssert`, `should`, `to`, `is`, `use`, `eq` or
  `equal`, then an upper-case letter or nothing (`assertEquals`, `toBe`,
  `isEqualTo`, `shouldBe`, `eq`, `equalTo`, `useState`).

Event plumbing is left out. A method is plumbing when it:

- is `addEventListener`, `removeEventListener`, `dispatchEvent`,
  `preventDefault`, `stopPropagation`, `createEvent` or `initEvent`, or ends
  in `listener`, in any case;
- is a handler: it starts with `on` and an upper-case letter (`onClick`), or
  with `handle` in any case;
- contains an input event: `TouchEvent`, `KeyEvent`, `PointerEvent`,
  `MotionEvent`, `DragEvent`, `InputEvent` or `AccessibilityEvent`;
- is a UI one-shot event holder: it ends in `LiveEvent`, or is
  `EventObserver`;
- is a DOM event type called with no receiver, with or without `new`:
  `Event`, `CustomEvent`, `UIEvent`, `MouseEvent`, `KeyboardEvent`,
  `FocusEvent`, `WheelEvent`, `InputEvent`, `PointerEvent`, `TouchEvent`,
  `DragEvent`, `CompositionEvent`, `ClipboardEvent`, `AnimationEvent`,
  `TransitionEvent`, `MessageEvent`, `ErrorEvent`, `ProgressEvent`,
  `PopStateEvent`, `HashChangeEvent`, `StorageEvent`, `SubmitEvent`,
  `BeforeUnloadEvent` or `PageTransitionEvent`. A bare `Event(…)` is also
  Android's one-shot event holder. `Analytics.Event(…)` has a receiver, so it
  can still be listed.

Except where they say "in any case", these two lists match a method's name as
written. For an Objective-C message, that name is its selector's first part.

A call in a matched call's arguments, or in those of a chained method its call
spec maps under `chain:` (to a target or to `null`), or one that wraps a
matched call, is left out too; a call in another chained method, such as
`.then(…)`, is listed. A declaration with no body, which reads like a call, is
left out as well: an interface or abstract method, a protocol requirement, an
overload, a C prototype in a header. The scan tells one from a call by a
declaring keyword (`fun`, `func`, `init`, `function`), a return type (the end
of a preprocessor line, as in `#endif`, is none), a typed parameter or a
modifier. A method in a TypeScript `interface` needs none of these: an
interface holds no calls, so `track(name, props);` there is left out too, as is
an untyped construct signature (`new(config);`). Only a declaration counts, so
the word `interface` in JSX text does not hide a call in the `{…}` after it. In
an object type (`type Api = { track(name, props); }`, or one nested in an
interface) or a class, a member with none of these is still listed. The same
rule keeps plain `tripl check` from sending such a declaration, when a call
spec names it, as a tracking call. The text shows the 10 largest groups besides
the `constant` ones; `--json` lists them all.

### Labels read as fields {#list-default-labels}

A call spec without `args:` maps every labelled argument to the field of the
same name. That is often right, but a label like `key` or `exclude` then reads
as a plan field. `--list` notes it, per event type:

```text
event: fields key, exclude are read from the labels key and exclude because the call spec has no args:; map them in args: (null drops one).
```

List the labels in `args:`, and map the ones that are not fields to `null`.

### Suppression markers {#list-suppressions}

`--list` is also where to audit the [`tripl-check-ignore` markers](#suppress).
Under each matched call a valid marker covers, a line shows the marker with
the codes it waives, its reason and its line. After the summary, one line counts
the markers, and the ones that suppress nothing follow:

```text
app/src/Cart.kt:12:9  event  analytics.track  name=cart_opened
    tripl-check-ignore[unknown_event] -- debug-only event, stripped from release builds (line 11)

Suppression markers: 3 read, covering 1 call site.
Suppression ignored: app/src/Debug.kt:7 tripl-check-ignore needs "-- <reason>".
Suppression on no matched call: app/src/Old.kt:3 tripl-check-ignore[unknown_event].
```

A marker on no matched call sits where no call spec matches a call: the call
was removed, or the config does not read it. Move the marker or delete it.

`--list` sends nothing, so it has no verdicts and cannot say whether a marker
on a call waives a finding. A marker with a misspelled code shows on its call
here like any other; only `tripl check` reports it, as `Unused suppression:`.
With no config (below) nothing matches, so the markers are counted and only
the malformed ones are listed. A repository with no marker prints none of these
lines. In `--json` they are `calls[].suppressions` and the top-level
`suppressions`.

### No config yet {#list-discovery}

With no `.tripl/check.yml` found and no `--check-config`, `--list` scans the
whole git repository it runs in, every file in a supported language. It skips
the built-in [excludes](#config-keys) and every hidden directory (`.venv`,
`.gradle`, `.next` and the like), which hold installed or generated code, not
your app's. Nothing can match, so it lists the calls that look like tracking: a
place to start the config. It needs a git checkout; outside one, it is exit 2. It reads at most
20000 source files. When it stops there, it says so: write the config with
`sources:` to scan the rest.

## Plan coverage {#coverage}

A check tells you which calls do not match the plan. To see the opposite, the
planned events your code never sends, add `--coverage`:

```bash
tripl check --coverage
```

After the usual result it lists the events with status `ready_for_dev`,
`implemented` or `live` that no scanned call matched, in three groups it never
merges: **not found** (the scanned files do not send the event), **possibly
sent** (a call of that event type has a value the scan could not read, so it
may be this event; [`--list`](#list) says how to make it readable) and **not
scanned** (the event type has no call spec in your config). A wrapper that
takes the event name as a parameter puts every event of its type in "possibly
sent" until you add a [call spec for the wrapper](#list-forwarders).

The report never fails the run, and it only knows the files under `sources`:
run it in each repository that sends events to the project. The groups and the
JSON keys are in the [CLI reference](../run/cli.md#tripl-check-coverage).

## Output formats {#output}

`--format` picks what goes to stdout, and `--report FORMAT=PATH` writes the
same result to a file. Repeat `--report` for every file your CI reads: one run,
one validation, the same verdicts in every file.

| Format | What it is |
|--------|------------|
| `text` (the default) | Human-readable: every item that is not a clean pass, with its location and findings, then a summary. A [suppressed](#suppress) finding is counted in the summary (`; 1 finding suppressed`), not listed, and a marker that suppresses nothing or matched nothing gets a line after it. |
| `json` (or `--json`) | One JSON document with a row for **every** item, passing ones included. See the [`check` document](../run/cli.md#check-document). |
| `sarif` | A [SARIF 2.1.0](https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html) log, for GitHub code scanning and other SARIF viewers. |
| `codequality` | A [GitLab Code Quality](https://docs.gitlab.com/ci/testing/code_quality/) report, for the merge request's Code Quality report on every GitLab tier. |
| `junit` | JUnit XML, for GitLab's test summary and the test reports of most other CI systems. |
| `markdown` | A note for a merge request: under a [gate](#new-findings), the events the change adds, removes or changes; then the findings that fail the run, and, with [`--strict-suppressions`](#strict-suppressions), the markers that do. See [Summarise a change](#summary). |

```bash
tripl check --report codequality=gl-code-quality-report.json --report junit=tripl-check.xml
```

**SARIF.** Each finding is one result and its code is the rule (`ruleId`).
A `policy_violation` result keeps that `ruleId` and names the policy's rule in
`properties.rule` and in its message.
Errors are `level: "error"`, warnings `level: "warning"` and info findings
`level: "note"`. A static finding carries a `physicalLocation` with a `region`
for its line and column. Its path is relative to the scan root, the `root` of
the check configuration (by default the directory that holds `.tripl/`), which
the log declares as `%SRCROOT%`. Keep `.tripl/` at the repository root so the
paths line up with the files code scanning shows. A payload finding from a file
points at the `--payloads` path as you typed it, so a relative path is relative
to the working directory the command ran in, and at the event's line. A payload
read from standard input has no file location: its finding carries a
`logicalLocation` naming the line or array position instead. SARIF is mainly
useful for the static mode. A [suppressed](#suppress) finding stays a result,
with `suppressions: [{"kind": "inSource", "status": "accepted",
"justification": <reason>, "location": <the marker>}]`, which code scanning
shows as dismissed. A marker that suppresses nothing is a result of its own,
rule `invalid_suppression` at `level: "warning"`, and an unused one rule
`unused_suppression` at `level: "note"`, both at the marker's line. With a
[baseline](#baseline), each result carries `properties.baselined` and the run
`properties.baseline`; SARIF's own `baselineState` is never set.

**Code Quality.** One issue per finding. `check_name` is `tripl/` and the code
(`tripl/unknown_event`); `severity` is `major` for an error, `minor` for a
warning and `info` for an info finding; `location` names the file and the
call's lines. The `description` of a `policy_violation` names the policy's
rule (`(rule naming.event)`); its `check_name` stays `tripl/policy_violation`.
A [suppressed](#suppress) finding stays in the report with the
same fingerprint, at `severity: info` and with its description starting
`Suppressed: <reason> — `, so GitLab shows it as neither new nor resolved. A
marker that suppresses nothing is a `tripl/invalid_suppression` issue
(`minor`), an unused one a `tripl/unused_suppression` issue (`info`).

**JUnit.** One test case per call site (or captured event), passing ones
included. A case is named after the call (its event type, name, field values
and callee) and never after its line, so it keeps its history in the CI system
when code above it moves; identical calls in one file are numbered (`#2`). Its
class is the file. It fails exactly when its call fails the run without a
[gate](#new-findings): an error, or a warning with `--strict`. It ignores the
gate and the [baseline](#baseline), as Code Quality does. A call where nothing was readable is skipped, and with
`--strict` it is a warning, so it fails. A warning without `--strict` passes,
with its findings as the case's output. A [suppressed](#suppress) finding fails
no case: it is listed in the case's output tagged `[suppressed: <reason>]`.
A `policy_violation` is listed as `policy_violation@<rule>`.

**Paths.** In Code Quality and JUnit, paths are relative to the repository root
(the nearest directory that holds `.git`), the way a CI system resolves them
against its checkout, even when `.tripl/` sits in a subdirectory of a monorepo.
The text, JSON and SARIF formats keep paths relative to the scan root.

**Fingerprints.** Every finding has a fingerprint, the same value in JSON
(`findings[].fingerprint`), SARIF (`partialFingerprints["triplCheck/v2"]`) and
Code Quality (`fingerprint`). It is built from what the call is (its file,
callee, event type, name and field values, and the finding's code and field),
never from its line, never from what the plan says and never from the rule of
a `policy_violation` (the [baseline](#baseline) does tell rules apart; a
fingerprint does not, so the ones a CI system already stored still match). So a CI system comparing
two runs, as GitLab's Code Quality report does, sees the same finding after an
edit above it moves it down the file, and a new one once the call itself
changes. Identical calls in one file are told apart by their order.
Suppressing a finding leaves its fingerprint as it was. A reported marker has a
fingerprint of its own, built from its file, its problem and its text, never
its line.

**JSON.** `status` is the plan's verdict. When the scan read a
`tripl-check-ignore` marker, the document also says what the markers did:
`results[].fails` and `results[].findings[].fails` say what fails the run,
`findings[].suppression` names the marker that waived a finding, `summary`
gains `suppressed` and `failing`, and `suppressions` lists every marker. With
no marker in the scanned files, none of these keys is present. Under a
[gate](#new-findings), and only then, `gate` says what was compared, every row
and finding gains `in_change` and `fails`, a finding `cause`, and `exit_code`
is the gated one. With a [baseline](#baseline), and only then, `baseline`
says what the file held and this run matched, every row gains `fails` and
every finding `baselined` and `fails`. With
[`--strict-suppressions`](#strict-suppressions), and only then,
`summary.failing_suppressions` counts the markers that fail the run and each
`suppressions` entry gains `fails`. See the
[`check` document](../run/cli.md#check-document).

**A run that could not finish writes no report**: a configuration or usage
error (exit 2), an instance that refused a request (exit 1) or was unavailable
(exit 4), or a crash. Nothing goes to stdout or to any `--report` file, and a
file an earlier run left at a `--report` path is removed, so it cannot pass for
this run's. That includes connection settings that do not resolve, such as a
`TRIPL_BASE_URL` without `https://` or a `--config` file that does not exist
(`--list` does not read them, so they cannot fail it).
Only a regular file is ever replaced or removed: a `--report` path that is or
names a directory (`reports/`), a link or a special file is refused (exit 2). A
command line the parser rejects outright, such as an unknown flag, leaves every
file alone, because it is refused before the command starts. A report that cannot be
written fails the run (exit 1) before anything is printed.

Human text and progress messages go to stderr when stdout carries `json`,
`sarif`, `codequality` or `junit`, so you can redirect stdout to a file.

## Exit codes {#exit-codes}

| Code | Meaning |
|------|---------|
| **0** | No errors, or only errors a `tripl-check-ignore` marker [suppresses](#suppress), or, under a [gate](#new-findings), that are not new in the change, or, with a [baseline](#baseline), that the baseline holds. Warnings are allowed unless you pass `--strict`, and malformed or unused markers unless you pass [`--strict-suppressions`](#strict-suppressions). `--write-baseline` exits 0 once it wrote the file, unless an item got no verdict. |
| **1** | At least one error, or at least one warning with `--strict`, that no `tripl-check-ignore` marker suppresses and that, under a gate, is new in the change and, with a baseline, is not in it. A malformed or unused marker fails the run on its own only with [`--strict-suppressions`](#strict-suppressions). Also: the instance refused a request (an invalid or expired key, a project the key cannot see, a redirect). Then no document or report is written. Also: the output could not be written to stdout for a reason other than a reader that closed the pipe (a full disk, `> /dev/full`). That is one line on stderr, `tripl: cannot write to stdout: ...`, and no report is left behind. |
| **2** | A config or usage error: no config file in static mode, invalid YAML, an unknown key or preset, a call without exactly one of `function` / `pattern` / `objc_selector`, a call's `labels` that is empty, neither an argument label nor a list of them, names `_`, lists one twice or names a part its `objc_selector` does not have, a call's [`set`](#fixed-values) that is not a mapping, gives a value that is not a string or a target it cannot set, or sets a target an argument is also mapped to, a call's [`compose`](#composed-fields) template that is malformed, names no argument or one the call cannot have, or builds a target an argument is also mapped to or `set` gives, a configuration that matches no call, a `--payloads` file that is not valid JSON, holds no events or holds an event with neither `event_type` nor `name`, no project, `--json` together with another `--format`, a `--report` that is not `FORMAT=PATH`, names one file twice or names a directory, a link or a special file, a `--branch` that matches nothing, `--branch` together with `--branch-if-exists`, or `branch` together with `branch_if_exists` in the config. Under a [gate](#new-findings): a gate flag with `--list` or `--payloads`, a `REF` that starts with `-`, no git, not a git checkout, a commit that is not in the clone, a repository git refuses as owned by another user, a git call over 60 seconds, or a patch that cannot be read, holds no diff or is not in git's format; all before any request. With a [baseline](#baseline): a `--baseline` file that is missing, not valid JSON or not a baseline, holds an entry tripl did not write, or is of another version, `fingerprint_key`, project or mode; a baseline file, read or written, that is also a `--report` path; `--baseline` with `--write-baseline`, `--write-baseline` with a gate flag or `--prune-baseline`, `--prune-baseline` without `--baseline`, any of them with `--list`, or a file to write that is a directory, a link or a special file; all before any request. [`--strict-suppressions`](#strict-suppressions) with `--payloads` or `--list`. |
| **4** | The instance was unavailable: it could not be reached, the request timed out, or it answered `429` or a `5xx`. Nothing was checked, and no document or report is written. Let it pass in CI when an outage of tripl should not block merges. |

A configuration that matches no call checks nothing, and a CI check must not
report that as a pass, so it is exit 2: usually a `sources:` glob after a
directory moved, or a call spec after a wrapper was renamed. `--allow-empty`
accepts it, for a repository with no tracking code yet, and also accepts a
`--payloads` file with no events.

`tripl check --list` checks nothing, so it never fails because nothing
matched: it exits 0 whenever the scan ran, and 2 for a config error or a flag
it refuses (see [List what the scan reads](#list)). Like every other mode, it
exits 1 when its output cannot be written to stdout.

`--strict` makes warnings fail the run, reports a `dynamic_value` finding for
every value the scanner could not read, and lists the calls where nothing was
readable (status `dynamic`), counting them as warnings. Use it in a gate you
watch, not in an unattended job, where a new dynamic value would turn the job
red.

`--branch` checks against a plan branch instead of main. Use it for a pull
request that ships code for events that are still on a plan branch under
review. An open branch is checked as it will be once merged into main as main
is now (see [A branch is checked merged with main](#plan-branch-merged)). The
branch has to exist: a name no plan branch has is exit 2. A merged
or closed branch is still read, from the copy it held when it ended, and the
run warns about it, because that copy no longer follows main:

```
Warning: plan branch checkout-v2 is merged, so this run read its frozen copy, not the main plan. Name no branch to read main, or use --branch-if-exists.
```

The warning does not change the exit code.

`--branch-if-exists` is the same flag for a job that cannot know: it checks
against the branch while it exists and is open, and against main otherwise.
See [Plan branches in CI](#plan-branch-ci).

## The scan cache {#cache}

A run keeps what it learned about each file it read, so the next run has less
to do. For each file's text it stores what the file adds to the symbol index
(enum cases, constants, functions that return a string) and whether any call
in it matches a call spec. The next run skips tokenizing a file it has seen
just to index it, and `tripl check` (not `--list`) skips a file with no
matched call and no `tripl-check-ignore` marker altogether. `--list` also
stores its whole output, so a run where nothing changed prints that output
again without scanning. Within one run, cache or not, the gate's scan of the
base (`--new-from-rev`, `--new-from-patch`) reuses the scan's work on every
file the change left alone.

What a run finds is the same with the cache and without it. Everything a
stored value depends on is part of its key: the file's text (by hash) and
language, the CLI's version and the code of its scanner, the Python version,
and, for whether a call matches, the event types in the check configuration.
`--list`'s output is keyed on the whole configuration and every file. An
edited file, another configuration or another CLI release looks up a key that
is not there yet; it never reads a stale value.

The cache is one SQLite file, `check-v1.sqlite`, in the first of these
directories that is set:

1. `--cache-dir DIR`;
2. the `TRIPL_CACHE_DIR` variable;
3. `$XDG_CACHE_HOME/tripl`, when `XDG_CACHE_HOME` is an absolute path;
4. `%LOCALAPPDATA%\tripl\Cache` on Windows, `~/.cache/tripl` elsewhere
   (macOS too).

A directory tripl creates is readable only by you (mode `0700`). tripl
ignores an existing cache directory, or a cache file (`check-v1.sqlite` and its
`-wal`, `-shm` and `-journal` files), that is owned by another user or writable
by group or others, whether it came from `--cache-dir`, `TRIPL_CACHE_DIR` or the
default location. The run goes on as if `--no-cache` were set, the exit code is
unchanged, and one line goes to stderr: `warning: scan cache not used: <path> is
owned by another user | is writable by group or others | is not a regular file;
fix its owner and mode or pick another --cache-dir`. To fix it, `chmod 700` the
directory and remove any foreign files in it, or use a directory you own. The
check is skipped on Windows. One file serves every
repository; once it passes 256 MiB, the rows used longest ago are deleted.
Runs at the same time share it, each waiting up to five seconds for the
other's write. Values are stored as JSON and checked as they are read; tripl
never unpickles anything from it. Opening the file only reads it, so a run
never waits there for another's write. When the directory cannot be created
or written, or the file is read-only or locked for longer than that, the run
goes on without the cache, or without saving to it, rather than failing. Only
a file that is not a database is deleted and replaced; a busy, locked or
read-only one is kept.

`--no-cache`, or `TRIPL_NO_CACHE=1`, turns the cache off for a run: nothing
is read from it or written to it. To clear it, delete the file.

## In CI {#ci}

[Check tracking code in CI](../how-to/check-tracking-in-ci.md) walks through
it: a read-only key for a bot user, the job for
[GitLab CI/CD](../how-to/check-tracking-in-ci.md#gitlab),
[GitHub Actions](../how-to/check-tracking-in-ci.md#github-actions) and
[other CI systems](../how-to/check-tracking-in-ci.md#other-ci), and how to make
the check block merges. In short:

- Pin the CLI to the version your instance runs (the image
  `ghcr.io/tripl-io/tripl-cli:X.Y.Z`, `pip install tripl==X.Y.Z` or
  `uvx tripl@X.Y.Z`): the two are released together.
- A read-only key (`tk_r_`) is enough, because the check only reads the plan.
  If you already keep a write key in secrets for
  [`tripl annotate`](../run/cli.md#in-a-github-actions-workflow), do not reuse
  it here. Mint a read key and scope it to the project.
- Write the report your CI shows: `codequality` and `junit` for GitLab, `sarif`
  for GitHub code scanning, `junit` for most others.
- To fail a merge request only on what it adds, [gate](#new-findings) the run
  on its base commit with `--new-from-rev`; the how-to has the line for each
  CI.
- To gate the default branch and a scheduled run too, where there is no diff
  base, commit a [baseline](#baseline) and pass
  `--baseline .tripl/check-baseline.json`.
- To keep the results in tripl, where each event's page shows where the code
  sends it, add `--upload` and use a `check_upload` key: see
  [Send results to tripl](#send-results-to-tripl).
- To check a merge request against the plan branch named like its git branch,
  see [Plan branches in CI](#plan-branch-ci) below.
- To make repeat runs faster, keep the [scan cache](#cache) between
  pipelines: see [Cache the scan in CI](#cache-ci) below.

To check captured events instead, for example from a UI test run that writes
what the app sent to `build/events.ndjson`, give the run a baseline of its own
and no gate flag (both `--new-from-rev` and a static baseline are refused with
`--payloads`):

```bash
tripl check --payloads build/events.ndjson --baseline .tripl/check-payloads-baseline.json --report junit=tripl-events.xml
```

The GitLab template and the GitHub action do that when their `payloads` input
is set; [Check the events your UI tests send](../how-to/record-events-in-ui-tests.md#ci)
has the recorders and the jobs.

### Cache the scan in CI {#cache-ci}

A CI job starts with an empty home directory, so the [scan cache](#cache) is
lost after each pipeline unless the CI saves and restores it. Without it, every
run is a cold one; with it, a pipeline only scans again the files a commit
changed.

In GitHub Actions, add a cache step before the one that runs the check. The
key changes every run, so each run saves what it learned, and the next run
restores the newest cache its branch can read (its own, or the default
branch's):

```yaml
      - uses: actions/cache@v6
        with:
          path: ~/.cache/tripl
          key: tripl-check-${{ runner.os }}-${{ github.run_id }}
          restore-keys: tripl-check-${{ runner.os }}-
      - uses: tripl-io/tripl-check-action@vX.Y.Z
        with:
          base-url: https://tripl.example.com
          api-key: ${{ secrets.TRIPL_READ_ONLY_KEY }}
```

In GitLab CI/CD, a cache must be inside the project directory. Point the
cache there and add a `cache:` to the job the template adds:

```yaml
tripl-check:
  variables:
    TRIPL_CACHE_DIR: $CI_PROJECT_DIR/.tripl-cache
  cache:
    key: tripl-check
    paths: [.tripl-cache/]
```

Restore only caches your own pipelines saved. Both CIs already keep them
apart this way: GitHub Actions per branch, and GitLab keeps protected
branches' caches apart from the rest by default. A cache another pipeline
could write is input to the run like any other.

### Plan branches in CI {#plan-branch-ci}

A change that adds an event usually comes in two parts: a plan branch in tripl
that adds the event to the plan, and a merge request that sends it. Name the
plan branch like the git branch and let the check find it:

```bash
tripl check --branch-if-exists "$CI_COMMIT_REF_NAME"
```

`--branch-if-exists REF` checks against the plan branch `REF` while it exists
and is open (any status but merged or closed). When no plan branch has that name, or the
one that has it is merged or closed, the run checks against the live main plan
and says which in one line after the summary:

```
Plan branch checkout-v2 not found: used the main plan.
Plan branch checkout-v2 is merged: used the main plan.
```

The exit code is the main run's, so most merge requests, which have no plan
branch, are checked as before. The match is exact, by name first and then by
id, the way `--branch` matches. A name that is main's own reads main and prints
nothing.

The same request can come from three places, highest first after `--branch`:
the flag, the `TRIPL_PLAN_BRANCH` environment variable, and `branch_if_exists`
in the check config. The [GitLab template and the GitHub
action](../how-to/check-tracking-in-ci.md#plan-branch) set the variable for you
with one input. In your own job, pass the branch name as data, never pasted
into the script: on GitHub set `TRIPL_PLAN_BRANCH: ${{ github.head_ref }}` in
the step's `env`, because a `${{ … }}` inside `run:` would execute a branch
name as shell. An empty variable is no request, and neither is an empty
`--branch-if-exists ""`, which is what the flag gets from a variable the
pipeline did not set. When the variable replaces another branch named by
`branch` or `branch_if_exists` in the check config, a line on stderr says so.

`--branch-if-exists` is refused with `--branch`, with `--list` and with a
[pinned](#pin) run (exit 2). The environment variable is never a refusal: under
`--list` it is ignored, and a pinned run and an
[`--upload`](#send-results-to-tripl) run ignore it with a line on stderr. A
check config that holds both `branch` and `revision` is still exit 2, whatever
the variable says.

#### A branch is checked merged with main {#plan-branch-merged}

A plan branch is a copy of main taken when it opened. Checked as that copy, it
lacks everything main gained since: a call to an event main added last week, or
a value main allowed since, would fail on the branch although it passes on
main. So a run against an open plan branch (from `--branch`,
`--branch-if-exists`, `TRIPL_PLAN_BRANCH`, a plan branch pattern or the check
config) checks against the plan as it will be once the branch merges into main
as main is now: what the branch changed comes from the branch, everything else
from current main. The instance builds that plan with the engine behind "Update
from main", and only reads: nothing on the branch or on main changes. When main
did change since the branch opened, the run says it after the summary:

```
Plan branch checkout-v2: checked as it will be once merged into main (main changed since the branch opened).
```

**Fields both sides changed.** When the branch and main changed the same field
differently (an event's allowed values, say), the check uses the branch's
version, unless a choice is already stored on the branch in "Update from
main", which then wins. Each such field is listed, so it is settled before the
branch merges; the text lists the first 10 of those that can change a verdict,
and the JSON report lists all of them:

```
Plan branch checkout-v2 and main both changed 2 fields since the branch opened, all read by this check, which used the branch's version unless a choice is stored on the branch; settle them in "Update from main" before the branch merges:
  - variable item_kind: allowed_values
  - event checkout:pay:tap: deleted on one side, changed on the other
```

A field that cannot change a verdict (a description, a colour) is counted on
that line, not listed. An event's position in the plan is never a conflict:
main's stands. An event's status follows the merge: the merge never archives
main's event because the branch archived it, nor moves it back down its
lifecycle, so the check sees what main will hold. A status both sides changed
is listed with `(main's version: the merge keeps main's status)` when that
rule kept main's, and the JSON report gives it `taken: "main"`.

**When the branch is checked as it stands.** The instance says why, and the
run prints it: the branch has no record of the main it was opened from, it was
opened before tripl kept a complete copy of it (a new branch with the same
changes is merged with main), or main changed a row the branch holds twice
under one name (resolve it in "Update from main"). A merged or closed branch is
a frozen record and is read as it ended, with the warning above. Under a
[gate](#new-findings), what main gained since the branch opened then fails on
the branch and not on main, so it counts as the branch's
(`cause: "plan_branch"`) even on a call the change left alone.

**An older instance.** An instance released before this check ignores the
request and answers from the branch as it stands, as it always did. The run
then reads the branch's diff once to learn whether main moved since the branch
opened, and when it did says so:

```
Plan branch checkout-v2 is behind main, and this instance cannot check a branch merged with main: what main gained since the branch opened can show up here as errors. "Update from main" on the branch fixes that, or upgrade the instance.
```

Under a [gate](#new-findings) those errors are counted as the branch's
(`cause: "plan_branch"`), because main's verdict does not have them, so a gated
run can fail on a call the change never touched until the branch is updated
from main or the instance is upgraded.

**What else to know.**

- The merge can also bring in an error the branch's copy hid: main archived,
  removed or narrowed something after the branch opened. Under a
  [gate](#new-findings) that is not counted against the change, because main's
  verdict has the same finding; a plain `--branch` run, or one with a
  [baseline](#baseline), fails on it, as a run against main would.
- Building the merge reads the whole plan, so each validate request that asks
  for it waits at least 60 seconds instead of the `--timeout` default of 10; a
  larger `--timeout` still wins.
- [`--coverage`](#coverage) still lists the branch's events as they stand.
- In the JSON report, an event main added after the branch opened carries
  main's `event_id`; the branch's own events keep the branch's ids.
- The [JSON report](../run/cli.md#check-document) says what was checked in
  `plan_branch.merged_with_main`, and SARIF in the run's
  `properties.mergedWithMain`.

#### Plan branches named after the tracker task {#plan-branch-pattern}

The match above is exact. Teams that name a plan branch after the tracker
task (`ABC-123`) and the git branch with a prefix and a slug
(`feature/ABC-123_new-paywall`) never get one, and every merge request is
checked against main. A plan branch pattern finds the plan branch name inside
the name asked for:

```yaml
# .tripl/check.yml
plan_branch_pattern: '[A-Z]+-[0-9]+'
```

It is a regular expression (Python's syntax) applied to the name from
`--branch-if-exists`, `TRIPL_PLAN_BRANCH` or `branch_if_exists`, never to
`--branch` or `branch`, which stay exact. Its first match is the plan branch
name; when it has a group, group 1 is (`^[a-z]+/([A-Z]+-[0-9]+)` takes the key
only right after the prefix). The same pattern comes from three places,
highest first: `--plan-branch-pattern REGEX`, the `TRIPL_PLAN_BRANCH_PATTERN`
environment variable (empty sets none), and `plan_branch_pattern` in the check
config; the [CI templates](../how-to/check-tracking-in-ci.md#plan-branch-pattern)
pass their `plan_branch_pattern` input as the variable. With a pattern the run
always says what it found and what it read, after the summary:

```unknown
Plan branch pattern [A-Z]+-[0-9]+ found ABC-123 in feature/ABC-123_new-paywall: used plan branch ABC-123.
Plan branch pattern [A-Z]+-[0-9]+ found ABC-123 in feature/ABC-123_new-paywall: plan branch ABC-123 not found, used the main plan.
Plan branch pattern [A-Z]+-[0-9]+ matched nothing in feature/login: used the main plan.
```

A name the pattern finds nothing in is checked against main, like a plan
branch nobody made: never an error. Case: a regular expression can match
regardless of case (`(?i)`) but cannot change it, so a name the pattern found
is looked up exactly first and then, when no plan branch has exactly that
name, regardless of case when one plan branch matches that way:
`(?i)[A-Z]+-[0-9]+` takes `abc-123` from `fix/abc-123-crash` and reads plan
branch `ABC-123`. Without a pattern the lookup stays exact. In the
[JSON report](../run/cli.md#check-document), `plan_branch` then also holds `pattern`: the
`pattern`, the `name` it was applied to and its `match` (null when it found
nothing). An invalid expression is exit 2. Names longer than 255 characters
are not matched; keep the pattern simple, since the branch name is chosen by
whoever pushes it.

**Plan merge and code merge: which first.** Take a plan branch `checkout-v2`
that adds the event `checkout:pay:tap`, and a merge request from the git branch
`checkout-v2` that sends it.

1. *Both open.* The merge request is checked against the plan branch merged
   with current main, where the event exists: green. Under a
   [gate](#new-findings), a finding the plan branch causes at a call the
   change left alone is new too.
2. *The plan branch merges first.* This is the order to use. The event is on
   main now. The next run of the merge request finds the plan branch merged,
   checks against main, prints `Plan branch checkout-v2 is merged: used the
   main plan.` and stays green. After the code merges, the default branch is
   green as well. [`tripl codegen --check`](codegen.md#header) stays green
   too: files generated from the plan branch differ from main's only by the
   branch name in their header, which is not compared.
3. *The code merges first.* The default branch is checked against main, where
   the event does not exist yet: `unknown_event`, and the default branch stays
   red until the plan branch merges. If your merge requests must be able to
   land first, keep the gate on the default branch report-only, or merge the
   plan before the code.
4. *The plan branch is closed.* The change to the plan was rejected. The merge
   request is checked against main and fails on the event the plan does not
   have, which is the signal that the code should not ship it.

Two things follow from how branches are named. A merged or closed plan branch
keeps its name, and a project cannot have two plan branches of one name: a git
branch that reuses the name of a merged plan branch is checked against main,
and cannot get a new plan branch of that name until the old one is deleted. A
closed plan branch that is reopened is open again, and is read again. And a run
that has no branch name of its own is checked against main:
a GitLab tag pipeline, the default branch, and a GitHub merge queue run, whose
ref is the queue's. A merge queue therefore checks the group against main even
though the pull request was checked against its plan branch, so with a merge
queue the plan branch has to merge before the pull request is queued. A GitLab
merge train keeps the source branch name and is checked like the merge request.

## Send results to tripl {#send-results-to-tripl}

By default a check's verdicts live only in the CI log. With `--upload` the run
is also recorded in tripl, under the commit, the ref, the repository and the
pipeline that made it:

```bash
tripl check --upload --report codequality=gl-code-quality-report.json
```

- **Where the run comes from.** `--upload` reads the CI system's own
  variables, never the checkout: in GitLab CI `CI_PROJECT_PATH`,
  `CI_PROJECT_URL`, `CI_COMMIT_SHA`, `CI_COMMIT_REF_NAME`, `CI_DEFAULT_BRANCH`
  and `CI_PIPELINE_URL`; in GitHub Actions `GITHUB_REPOSITORY`,
  `GITHUB_SERVER_URL`, `GITHUB_SHA`, `GITHUB_HEAD_REF` (a pull request's source
  branch) or else `GITHUB_REF_NAME`, `GITHUB_RUN_ID`, and the default branch
  from the event payload (`GITHUB_EVENT_PATH`, `repository.default_branch`; a
  `schedule` run, whose payload names no repository, runs on the default branch
  by GitHub's own rule). Whether it is a merge request pipeline comes from
  `CI_PIPELINE_SOURCE`, `CI_MERGE_REQUEST_IID` and
  `CI_EXTERNAL_PULL_REQUEST_IID` in GitLab, and from `GITHUB_EVENT_NAME`
  (`pull_request`, `pull_request_target`, `merge_group`) in GitHub Actions.
  When the run was made comes from `CI_PIPELINE_CREATED_AT` and
  `CI_COMMIT_TIMESTAMP` in GitLab, and from the pushed commit's
  `head_commit.timestamp` in a GitHub push payload; each is sent in RFC 3339
  form (in UTC when it has an offset), and one that is not a timestamp is not
  sent.
  Anywhere else it is refused (exit 2) before anything is scanned or sent.
- **The default branch decides what the run is for.** A run on the
  repository's default branch becomes its *current* run: each call it found,
  with its file, line and findings, is what "used in code" shows on the event,
  until a newer default-branch run replaces it, so a call removed from the
  code disappears. A run on any other ref (a feature branch, a tag) goes to the
  check history only, as a summary: counts per status, commit, ref and
  pipeline. So does every merge request or pull request run, even one whose
  source branch has the default branch's name (`main` into `release`, a
  fork's `main`): it checks a merged tree, not the default branch.
  `--default-branch NAME` names the default branch when the CI's is not the
  one you mean; with none known, the run goes to the history only.
- **The newest run wins, not the last to finish.** A default-branch run older
  than the current one goes to the history only, so a retried old pipeline
  that finishes last never puts old code back. Older is by pipeline creation
  time when both runs carry one (GitLab), else by commit timestamp when both
  carry one; with neither to compare, the later upload replaces the current
  run.
- **One snapshot per repository and check directory.** A project checked from
  several repositories (iOS, Android, web) keeps one current run for each. In a
  repository holding several apps, each checked with its own check config, the
  check directory tells them apart: each keeps its own snapshot, and "used in
  code" lists them one by one. It is the directory the config scans (its
  `root`, by default the directory holding `.tripl/`, relative to the
  repository root) when the config is that directory's own `.tripl/check.yml`;
  a config kept anywhere else (`ci/web.yml`, `.tripl/web.yml`) is named by its
  own path instead, so two configs that scan one directory with different
  `sources` keep a snapshot each. A check of the whole repository is directory
  `.`.
- **Against the live plan only.** The run records which plan event each call
  sends, so it is refused with a plan branch or a pinned plan revision, from a
  flag or from the check config (`--revision live` is fine; `--branch-if-exists`
  and `branch_if_exists` are refused too), and with `--payloads` and `--list`.
  A `TRIPL_PLAN_BRANCH` exported for the whole pipeline is ignored, with a line
  on stderr, so the upload job still runs against the live plan.
- **It never changes the verdict.** The upload is sent once the check has
  finished, before the reports are written, and one line on stderr, after the
  run's own output, says what was recorded, or why not. A failed upload (a
  `read` key, an outage, a run of more than 5,000 calls) is a warning, and the
  exit code is the check's own. With `--json` the document's
  [`upload` key](../run/cli.md#check-document) says the same: `ok`, and
  `error` when it failed.
- **The key.** The upload is a write of its own, not a plan edit. Mint a key
  of scope `check_upload` (`tk_c_`, under **Settings → API keys**, bound to the
  project): it reads like a read key, which is all the check itself needs, and
  may record check runs and nothing else. A **viewer** of the project may mint
  one and upload with it; tripl refuses to mint one for a project its user
  cannot open. A browser session or a `write` key still needs an editing role
  (permission `check_runs.upload`).
- **Retention.** Every run but the current ones is deleted after
  `CHECK_RUN_RETENTION_DAYS` (default 90; see
  [Configuration](../run/configuration.md#operational-history-retention)).

In the app, an event's page lists under **Used in code** the places each
repository's current run found it at, as `file:line`, with the run's ref,
commit and age; **Settings → Project → Check runs** lists every run kept, and
holds the link template that turns each place into a link to the file
(`https://github.com/org/app/blob/{commit}/{path}#L{line}`, or
`{repository_url}/-/blob/{commit}/{path}#L{line}` for GitLab). The same reads
are in the API ([Check runs](./agent-api-guide.md#check-runs)).

## Related pages {#related}

- [`tripl check`](../run/cli.md#tripl-check) on the CLI page: every flag.
- [Check tracking code in CI](../how-to/check-tracking-in-ci.md): the jobs for
  GitLab, GitHub and other CI systems.
- [Check the events your UI tests send](../how-to/record-events-in-ui-tests.md):
  recorders for payload mode, and its CI jobs.
- [Agent API guide: plan validation](./agent-api-guide.md#plan-validation): the
  endpoint behind the check, for your own tools.
- [Properties & templates](../use/variables-and-templates.md): documented values
  and `${property}` placeholders.
