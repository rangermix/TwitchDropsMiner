# Release Notes - v2.9.3

### Claims and campaign selection

- If you rank reward types, TDM keeps the next drop's priority while
  waiting for the automatic claim that unlocks it. This avoids switching
  to a lower-priority campaign during the wait.
- If Twitch refuses a claim for a completed regular drop after an inventory
  refresh, TDM stops watching for that drop and any drops that depend on it.
  Manual Mode can end if nothing else is available for the selected game.
- If TDM cannot read Twitch's reply to a regular drop claim, it waits
  for fresh inventory before deciding whether to try again.

### Dashboard and inventory

- The dashboard blocks early saves that could reset your Mining list,
  mining hours or reward type order to defaults. If you tried to save
  too early, try again once your settings appear.
- If Twitch sends an HTML error page or incomplete JSON during an inventory
  refresh, TDM keeps the last complete inventory and stays running.

### Installation and login

- Updated the locked versions of FastAPI, Starlette, Pydantic, python-dotenv
  and related packages used for development and desktop helper builds.

Follow the [Docker update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation)
and keep your existing data mount. If you use the desktop helper, download
the matching v2.9.3 archive from this release.

# Release Notes - v2.9.2

### Claims and history

- Manual Mode stays with your game while an automatic claim can unlock the
  next drop in a chain. If the claim event is missing, TDM still checks
  inventory after one minute. A failed claim also triggers an inventory check.
- A missing drop or reward name no longer interrupts claim notifications or
  hides your history on restart. TDM can read affected entries in the current
  history file. Previously saved `.bad` backups remain separate.

### Dashboard

- A late claim no longer replaces another drop's progress or brings back
  a stopped timer. Connection totals now exclude retired sockets.
- Inventory uses your language for the game search hint and the message
  shown when no campaigns match your filters.
- The dashboard has a brief window to receive final console messages
  before the server closes its connections.

### Installation and login

- The desktop helper allows more time for the browser to release temporary
  files after it exits. It also includes the truststore 0.10.5 fixes.
- The Docker image now includes the project's MIT license at `/app/LICENSE`.

Follow the [Docker update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation)
and keep your existing data mount. If you use the desktop helper, download
the matching v2.9.2 archive from this release.

# Release Notes - v2.9.1

### Inventory and claims

- When Twitch cannot return a complete inventory, TDM keeps the last good list
  and retries automatically. A temporary outage no longer clears a healthy
  channel selection or forces a restart.
- If Twitch reports full watch time but the claim event is missing, TDM checks
  inventory again after one minute. It still needs a claim ID from Twitch.
  Refreshing no longer repeats a confirmed regular claim or its notifications
  during the same session.

### Dashboard and settings

- A failed sign-in no longer masks the current session renewal status. A closed
  login viewer no longer hides server errors or offers Retry during verification.
  Diagnostics distinguish more DNS and browser script failures. Proxy routing
  has not changed.
- **Add to mining list** in Inventory now respects the existing option to mine
  campaigns reported as **Not Linked**. It does not link accounts or change claim
  eligibility.
- When only **Path of Exile 2** is available, entering **Path of Exile** lets you
  choose the original title or the sequel instead of silently adding the sequel.
- UTF-8 settings files with a byte order mark now load. TDM syncs saves before
  replacing the previous file. If settings are unreadable, restore or repair
  them rather than starting with unintended proxy or automatic-claim defaults.

### Updating

Follow the [Docker update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation)
and reuse your data mount. If you use the optional desktop helper, download the
matching v2.9.1 archive from this release.

# Release Notes - v2.9.0

### When drop progress stops

If Twitch reports the same watched minutes for a regular drop for ten minutes, TDM
can try another eligible channel. It keeps your manual picks and only switches if
the new channel can progress the same drops. Missing readings and local estimates
do not count. If three consecutive watch attempts fail on the replacement, TDM can
return to the original broadcast while it is still eligible.

Separately, if TDM reaches its 15-minute estimate limit twice within six hours
and Twitch still shows no change, it can pause the drop for up to six hours.
This leaves time for a final attempt when possible.

### New options (off by default)

- **Settings → Mining → Prefer small streamers** favors fewer viewers among otherwise
  equal candidates. Viewer counts alone do not interrupt the current stream.
- **Settings → Notifications** can alert you through Telegram or Discord when a wanted
  campaign with unclaimed drops ends within 24 hours. **Problems** can alert you
  after 30 minutes logged out or 15 minutes without a successful watch request on
  the same broadcast during mining hours.

### Other changes

- TDM rechecks known campaign and drop windows between inventory refreshes. Manual
  Mode looks for another eligible channel in the selected game first.
- TDM records confirmed claims before sending notifications. Open Reward Campaigns
  can use alternative artwork when a reward thumbnail is missing.
- **Settings → General** now supports SOCKS5 proxies without credentials. Include
  the port and use `socks5://` or `socks5h://`. If your proxy port only accepts HTTP,
  use `http://` instead. The embedded sign-in browser still uses the container network.

### Updating

Docker is the only supported miner deployment. Follow the
[update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation)
and reuse your existing data mount. If you use the optional desktop helper, download
the matching v2.9.0 archive from this release.

# Release Notes - v2.8.0

This update introduces powerful new granular control over auto-claiming and significantly improves the stability and reliability of the miner. We’ve hardened the system against crashes and errors to ensure your mining runs smoother than ever.

### ⚙️ Auto-Claim Control
- **Global & Granular Overrides**: You now have full control over auto-claiming! You can toggle auto-claim settings at the global, game, and specific campaign levels, allowing for a more tailored experience.

### 🛡️ Reliability & Stability
- **Robust Error Handling**: We’ve implemented "guards" throughout the application. If a specific game lookup fails or settings are misconfigured, the miner will now skip the issue and keep running instead of crashing.
- **Settings Hardening**: Input fields for connection quality and refresh intervals are now automatically clamped to safe, valid ranges. This prevents accidental invalid entries from breaking your configuration.
- **Smart Recovery**: If your language settings or drop history files become corrupted or unreadable, the app will now gracefully fall back to defaults or quarantine the bad files rather than stopping the mining process.

### 🐛 Bug Fixes
- **Drop History Protection**: Fixed an issue where corrupted history files could be overwritten or erased; the app now safely moves problematic files to a `.bad` directory for your review.
- **Startup Resilience**: The miner will no longer hang or crash if it encounters a missing language file or unexpected directory lookup error during startup.
- **Exit Request Handling**: Resolved an issue where the miner would ignore shutdown requests if they occurred during a lookup process.

### 📚 Under the Hood
- **Python 3.12 Support**: We’ve officially updated our development targets to Python 3.12, ensuring better performance and compatibility with modern standards.
- **Contributor Credits**: A big thank you to **rangermix** and **Rotograph** for their contributions to these new features and stability improvements!

# Release Notes - v2.7.1

This patch fixes embedded Twitch sign-in and makes server-side session verification and renewal use the configured proxy.

- **Embedded sign-in:** TDM prefers Firefox 143 or newer and falls back to Chromium when compatible Firefox is unavailable. After Twitch confirms sign-in in Firefox, select **Finish sign in** or close the embedded browser window. ([#235](https://github.com/rangermix/TwitchDropsMiner/pull/235))
- **Proxy support:** The server-side Chromium browser now uses the HTTP or HTTPS proxy saved in **Settings → General** for token verification and renewal, including proxies that require Basic authentication. Embedded sign-in still follows the container's network. CI and a local authenticated proxy smoke test passed; live Twitch sign-in and renewal through a proxy were not verified. ([#231](https://github.com/rangermix/TwitchDropsMiner/pull/231))
- **Documentation:** The README now includes an updated project logo and light and dark dashboard screenshots. ([#229](https://github.com/rangermix/TwitchDropsMiner/pull/229))

To update, follow the [installation and update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation) and keep your existing data mount so your settings and valid sessions are preserved.

# Release Notes - v2.7.0

TDM now supports watch-based sitewide Open Reward Campaigns, including the daily
GTA DVD Chest from the GTAVI Launch Celebration.

- Add the campaign’s category to **Settings → Games → Mining list** and enable its
  reward type. For the GTA DVD Chest, select **Grand Theft Auto VI** and **Other reward**.
- Inventory shows **Times earned** for repeat rewards. Daily goals wait for the next
  eligible window. Each newly observed grant gets its own history entry and can
  trigger your configured claim alerts.
- If Twitch leaves watch progress unchanged through two 15-minute attempts, TDM
  pauses that goal for up to six hours so other selected games can progress.
- Rewards without artwork keep their names and types in Inventory and its filters.

Support covers watch goals on sitewide campaigns. Subscription goals and
game-specific Open Reward Campaigns are outside this release’s scope.

# Release Notes - v2.6.0

This release adds an optional preference for channels you follow, new-version
notifications, and an explanation of the Wanted Drops Queue order. It also fixes
missed channel switches, repeated claim notifications, and Docker process buildup.

## Mining and the dashboard

- In **Settings → Mining**, enable **Prefer channels I follow** to favour a followed
  channel when the candidates have the same priority and offer the same eligible
  drops. TDM checks up to 100 live followed channels, including streams outside
  the game directory's top results. The option is off by default.
- Select **ⓘ** next to the **Wanted Drops Queue** to see how the temporary order,
  saved Mining list, reward priorities, and fallback games affect the queue.
- TDM rechecks the current channel when it refreshes channels or a watch request
  fails. If a stream has ended, the miner can switch even when it missed the Twitch
  offline event. Reconnecting to the dashboard refreshes the full channel list and
  clears a stale **Now Watching** card when no channel is being watched.

## Notifications and claims

- **Settings → Notifications** has separate choices for claimed drops and new
  releases. Claim alerts stay on by default. Release alerts are off by default.
  When enabled and a provider is configured, TDM checks at startup and every
  six hours. Discord and Telegram track successful deliveries separately, so one
  provider can retry without repeating a notification already sent by the other.
- TDM keeps completed unlinked game rewards in Inventory while waiting for
  Twitch to report the account link. During that time it removes the completed
  reward from the mining queue and skips the claim and its notification.
  Drops containing only badges or emotes can still be claimed without linking.

## Docker and updating

- The Docker image runs a built-in init process and invokes its health probe
  directly. This prevents timed-out probes from leaving behind zombie processes
  and exhausting the container's process limit.
- Follow the [installation and update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation)
  to recreate the container with the same data mount, any log mount, timezone,
  and custom runtime options. Keep the data directory to reuse settings and valid
  saved sessions. Reload the dashboard to load the versioned frontend assets.
  If you use a desktop login helper, download the matching v2.6.0 archive and
  check it against `SHA256SUMS`.
- Automated tests and local browser checks cover these changes. Live Twitch
  sign-in, session renewal, and reward progress were outside this validation.

# Release Notes - v2.5.0

This minor release adds temporary queue ordering, reward artwork and live queue
progress, helper HTTPS certificate options, and a Linux renewal-browser startup fix.

## Wanted Drops Queue

- On Main, drag game cards to change the mining order, or press and hold before
  dragging on a touch screen. The order takes precedence over the normal game,
  reward-type and fallback order without adding games or changing the saved Mining
  list. Restarting, resetting the order or changing the Mining list restores the
  saved default.
- Queue rows show available artwork from a wanted reward, the same progress bar as
  Inventory, and current/required minutes with a percentage. A reward named like its
  drop is listed once. Live progress updates preserve campaign-link focus and ongoing
  drag/touch gestures; long additional reward names wrap inside their cards.
- Header controls and the Inventory toolbar align more consistently. Long translated
  button labels can grow on narrow screens instead of being clipped.

## Browser startup and renewal

- Preserve Chromium's private control pipes through display wrappers such as
  `xvfb-run`, fixing a browser-start failure that can prevent server-side sign-in
  validation or session renewal. Private profiles, process cleanup and the existing
  account/catalog validation remain in place.
- Linux source installations warn when missing `xvfb-run` forces a headless fallback.
  Install `xvfb` and `xauth`, or use Docker. An integrity rejection in that mode is
  identified as `headless_fallback`; it does not prove the mode caused the rejection.

## Helper HTTPS certificates

- Matching v2.5.0 helpers support `--ca-file` to trust a custom CA certificate for
  their connection to TDM while keeping certificate and hostname verification on.
  Prefer this for a self-signed dashboard or reverse proxy; see the
  [certificate guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Authentication#helper-https-certificates).
- The explicit `--insecure` option disables verification for the helper-to-TDM
  connection only. It is off by default, warns before connecting, and is restricted
  to HTTPS destinations resolving entirely to supported private or loopback addresses.
  It cannot be combined with `--ca-file`. It does not change Twitch, browser or miner
  HTTPS verification, follow redirects or bypass session checks. An attacker on that
  connection could steal the session; use a trusted certificate whenever possible.

## Build and update

- Native artifact transfers use pinned Node-24-native actions, preserving archive
  packaging and checksums and failing on digest mismatches. Python validation covers
  both Ubuntu 24.04 and 26.04.
- Update to `rangermix/twitch-drops-miner:2.5.0` while preserving the same data mount,
  settings, timezone and custom container options. Reload the dashboard to receive
  the new versioned frontend assets. See the
  [installation and update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation).
- Download the matching 2.5.0 helper for Windows x64, Linux x64, macOS arm64 or macOS
  x64. Archive checksums are listed in `SHA256SUMS`. Existing valid saved sessions do
  not require a data reset.
- Automated tests and browser checks do not guarantee Twitch sign-in, future
  unattended renewal or reward progress. Twitch's Drops inventory remains authoritative.

# Release Notes - v2.4.0

This minor release organizes Settings into tabs, adds temporary mining pauses, and
brings reward priorities, Inventory shortcuts and dashboard security fixes together.

## Hostname configuration when updating

- The dashboard now rejects untrusted host names to protect against DNS rebinding.
  Custom names such as `nas.lan`, `nas.fritz.box` or a Tailscale `ts.net` name need
  `ALLOWED_HOSTS`, or `PUBLIC_BASE_URL` for the browser-facing URL. IP addresses and
  supported local names continue to work. See the
  [allowed-host guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Dashboard-access#allowed-host-names).
- Proxy passwords are masked in the dashboard, API and logs. **Set Proxy** saves the
  proxy separately; an edited masked address is rejected without changing settings.
  Sensitive connection errors use fixed messages, and network dependencies are updated.

## Settings and mining controls

- Settings has five tabs: **General**, **Mining**, **Games**, **Notifications**, and
  **Account & Maintenance**. Existing settings are retained. Reload Campaigns remains
  in Inventory and beside the Mining list; cache clearing, diagnostics and logout are
  in Account & Maintenance.
- **Pause** can stop watching for 10 minutes, 1 hour, until the next midnight in the
  miner's local timezone, or until you resume. Timed pauses end automatically, and
  mining hours still apply after resuming. Pause is not saved across restarts and does
  not disable claiming already-earned rewards.
- **Mining → Reward types** combines mine/do-not-mine choices with optional drag or
  position-number ordering. Preferred types come first among currently earnable
  rewards; earlier deadlines break ties. Selected games stay ahead of fallback games,
  and the saved game order is unchanged. Ordering is off by default. The guide explains
  game rewards, chat badges, chat emotes and unrecognized **Other** rewards.
- Invalid updates and failed saves keep all previous settings intact. Delayed replies
  preserve later game-list and reward choices, and keyboard focus survives saves,
  native Tab navigation and control redraws.

## Games and Inventory

- The Mining list shows known account-link status. Available Games can filter linked
  or unlinked games and offers **Select Linked** while preserving existing priorities.
- Inventory has expandable campaigns, card/list view buttons and grouped filters.
  **Add to mining list** appends a linked game without replacing the saved order.
  Expansion and focus are preserved during updates; cards stay in their columns.
- Narrow-screen controls wrap instead of being clipped. New and changed labels are
  included in all 20 languages.

## Session renewal and updating

- Linux/macOS control the private session-renewal browser through a private pipe;
  Windows keeps loopback control. Commands on an already closed browser session fail
  promptly. Browser cleanup and same-account/catalog validation remain required.
- Update to `rangermix/twitch-drops-miner:2.4.0` while keeping the same data mount,
  timezone and custom container options. Reload the dashboard for the versioned
  frontend assets. Download matching 2.4.0 helpers for Windows x64, Linux x64, macOS
  arm64 or macOS x64; archive checksums are in `SHA256SUMS`.
- Automated tests and isolated browser checks do not guarantee live Twitch progress,
  successful sign-in or every future unattended renewal.

# Release Notes - v2.3.2

## Discord reward artwork

- Add the first usable public Twitch reward image to successful drop-claim
  notifications. Bundles retain every reward name, and missing or unsupported
  artwork falls back to the existing text embed.
- Forward only bounded HTTPS Twitch CDN URLs without credentials, query values,
  fragments or control characters. The miner does not download the artwork.
- Preserve successful Twitch claims, notification failure isolation, disabled
  mentions, redirect refusal, timeouts and redacted diagnostics.

## Validation and contribution guidance

- Validate submitted Python source without CI automatically rewriting it. Regression
  tests cover clean source, fixable lint violations and invalid syntax.
- Require current before/after screenshots for changes to existing dashboard views,
  with sample data or flattened redaction of personal information. Contributor and
  agent guidance explains where to attach images and how to handle missing evidence.

Update the miner and downloaded desktop helpers to the matching 2.3.2 release while
preserving the existing data mount, settings and container options.

# Release Notes - v2.3.1

This patch repairs server-side Twitch session proof issuance and recovery, improves
embedded sign-in, and fixes missing or outdated progress reconciliation.

## Sign-in and session renewal

- Use the integrity endpoint's dedicated request headers and, where available, an
  ordinary Chromium window on a private virtual display for SDK issuance and renewal.
- Recover after SDK cookies expire when the saved WEB OAuth identity remains valid.
  A fresh proof, matching account and valid campaign catalog are still required;
  rejected credentials continue to require sign-in.
- Complete embedded sign-in automatically after the temporary browser observes a
  login cookie. **Finish sign in** remains available. Password saving is disabled
  in that temporary browser.
- Add the native noVNC sidebar with an explicit clipboard panel for pasting into the
  remote browser. Clipboard text is cleared after sending or closing the panel.
- Offer an advanced existing-session auth-token option through the same account,
  proof and catalog validation. This does not restore the legacy device-code flow.

## Progress reconciliation

- Run periodic Twitch progress queries while a reward still has time remaining,
  independently of the dashboard countdown.
- Ignore a pending query when a newer observation, claim or replacement supersedes
  it. Superseded empty or failed replies cannot add estimated progress either.
- Preserve mining hours, cancellation, eligibility and existing estimation behavior
  when no newer observation supersedes the request. Local estimates are not proof of
  Twitch credit; Twitch's Drops inventory remains authoritative.

## Updating

Update to `rangermix/twitch-drops-miner:2.3.1`, preserving the existing data mount,
settings, timezone and custom container options. Reload the dashboard to receive the
new versioned sign-in assets. No data reset or credential-file export is needed.
See the [installation and update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation).

Matching desktop helpers cover Windows x64, Linux x64, macOS arm64 and macOS x64;
archive checksums are listed in `SHA256SUMS`. Automated regression tests and isolated
browser checks do not guarantee fresh-token acceptance or every future unattended
renewal; Twitch can still reject a session or withhold progress.

# Release Notes - v2.3.0

This minor release adds automatic fallback beyond your saved game priorities, daily
mining hours, Discord claim notifications, and clearer desktop-helper login errors.

## Game priorities and automatic fallback

- **Priority list only** is enabled by default, preserving mining of selected games.
  Disable it in Settings → General to prefer those games and mine other eligible
  games when no selected game can currently progress. Other games stay out of your
  saved priority list; an empty list with fallback enabled allows all eligible games.
- Fallback games prefer campaigns ending soonest. Selected Special Events and IRL
  campaigns retain precedence over fallback on participating cross-category channels.
- Both modes retain reward-type preferences, account eligibility, expiry, ignored
  names and dependency rules. Zero-minute subscription rewards and empty groups do
  not enter the wanted queue. Claiming the last wanted reward refreshes selection,
  including campaigns that still contain unwanted rewards.
- Failed mode saves restore the confirmed option and show an error; unrelated
  settings saves do not overwrite a pending mode change.

## Daily mining hours

- **Settings → Mining Hours** can limit watching to a daily time window. **All day
  (24/7)** remains the default; overnight windows are supported.
- Times follow the miner host's local timezone, including Docker's `TZ` setting.
  Outside the window, watching stops while login remains available. Deferred reloads
  and mining-policy changes resume with fresh inventory when the window opens.
- This pauses watching, rather than earned-reward claims already handled by the
  existing claim paths. Invalid hours and failed saves do not silently change the
  active schedule.

## Discord claim notifications

- Configure a Discord webhook in Settings to receive alerts after successful drop
  claims, including startup, inventory-refresh and websocket claim paths.
- Saved webhook credentials stay server-side and are masked in the dashboard. Test,
  save and remove controls report failures; notification failures do not undo a
  successful Twitch claim, and repeated claim events do not send duplicate alerts.

## Login-helper diagnostics

- Desktop-helper failures identify the stage and a redacted error code, making
  admission, Twitch sign-in and catalog validation failures easier to distinguish.
- Retry and cleanup preserve the existing account, origin and credential boundaries.
  Diagnostic output excludes session credentials and browser-profile contents.

## Updating

Update to `rangermix/twitch-drops-miner:2.3.0`, preserving the existing data mount,
settings, timezone and custom container options. Reload the dashboard after upgrading
to receive the new versioned assets. Existing settings retain strict game selection
and all-day mining unless you change those options. See the
[installation and update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation).

Matching desktop helpers cover Windows x64, Linux x64, macOS arm64 and macOS x64;
archive checksums are listed in `SHA256SUMS`. These controls do not guarantee Twitch
progress or reward delivery; check Twitch's Drops inventory for authoritative progress.

# Release Notes - v2.2.2

This patch skips channels that Twitch reports as banned for your account and adds
deidentified diagnosis files for bug reports, addressing
[#165](https://github.com/rangermix/TwitchDropsMiner/issues/165).

- Exclude both permanent and temporary bans from discovery and watching, including
  manual selections. Temporary bans stop excluding the channel at their reported
  expiry; otherwise a later check must confirm that the ban is gone.
- Preserve confirmed bans through failed checks and **Clear All Cache**. Missing
  ban information does not create a ban or change other campaign eligibility checks.
- Add **Settings → Dump diagnosis data** in all 20 languages. Reproduce the problem,
  then save miner state, runtime/browser details, progress, and recent sanitized
  responses from the miner's operational APIs in the existing data volume at
  `/app/data/diagnostics`.
- Replace identities and free text with aliases and exclude credentials, headers,
  cookies and browser profiles. Diagnosis files retain bounded recent evidence,
  with ten files kept at up to 8 MiB each. Files are not uploaded automatically.
- Keep Twitch-reported progress separate from local estimates in diagnosis data.

Update to `rangermix/twitch-drops-miner:2.2.2`, preserving your existing data mount,
settings, timezone and container options. Reload the dashboard after upgrading to
load the new controls. See the
[installation guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation)
and [diagnosis guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Troubleshooting#save-diagnosis-data).
Matching desktop helpers cover Windows x64, Linux x64, macOS arm64 and macOS x64;
their archive checksums are listed in `SHA256SUMS`.

# Release Notes - v2.2.1

This patch fixes stalled Twitch Drop progress reported in
[#163](https://github.com/rangermix/TwitchDropsMiner/issues/163).

- Restore watch traffic by polling stream playlists and sending HEAD requests for
  each new media segment. Stream audio and video are not downloaded.
- Deduplicate successful segments, preserve state across ordinary stream metadata
  updates, refresh expired playlist URLs, and stop requests when watching changes.
- Bound network waits so a failed segment cannot stall the miner. Keep minute
  telemetry and progress fallback on their existing cadence despite faster polling.
- Handle malformed playlists safely without printing signed stream URLs or bodies.

Update to `rangermix/twitch-drops-miner:2.2.1`, preserving your existing data mount,
settings, timezone and container options. Valid saved logins remain usable. See the
[installation and update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation).
The release also includes matching desktop helpers for Linux x64, Windows x64,
macOS arm64 and macOS x64, with archive checksums in `SHA256SUMS`.

# Release Notes - v2.2.0

This minor release refreshes the dashboard and adds control over campaigns reported
as Not Linked, alongside browser cleanup fixes and Docker dependency updates.

## Refreshed dashboard

- A more compact, responsive header groups navigation, account information and
  connection controls across desktop, tablet and mobile screens. Account and renewal
  messages retain their full text in tooltips when space is limited.
- The watched-channel thumbnail is optional and **off on each page load**. Enable
  it from Now Watching to see a static image; TDM does not play stream video or audio.
- Updated controls and guidance are available in all 20 supported languages.

## Account-link controls

- Inventory now offers **All / Linked / Not Linked** filters. The selection is saved,
  and the previous Not Linked checkbox preference migrates automatically.
- Settings adds **Allow mining campaigns reported as Not Linked**, default **off**.
  Enable it to attempt mining when you believe Twitch's reported link status is
  incorrect or stale. Other campaign, channel, timing, prerequisite and ignore checks
  still apply, and campaign cards keep the reported Linked/Not Linked label.
- The warning explains that this option does not link accounts or guarantee Twitch
  progress, claims or in-game rewards. TDM can show estimated minutes; check Twitch's
  Drops inventory and link the correct game account for reward delivery.
- Failed saves restore the confirmed override value, and unrelated settings saves
  cannot silently undo a recent toggle.

## Fixes and maintenance

- Closing or disconnecting the embedded sign-in viewer no longer causes the cleanup
  traceback addressed in [#159](https://github.com/rangermix/TwitchDropsMiner/pull/159).
- Chromium cleanup uses Windows process APIs without requiring Unix-only signals.
  Platform-specific persistence and lifecycle tests now pass on Windows, and Firefox
  URL rejection tests tolerate scheduling delays while retaining their validation.
- Docker builds refresh Alpine packages and Chromium and remove unused noVNC server
  dependencies.

## Updating

Update to `rangermix/twitch-drops-miner:2.2.0` while preserving your existing `/app/data`
mount, settings, timezone and container options. See the
[installation and update guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation).
Reload the dashboard after upgrading to load the new UI assets. If you use the desktop
helper, download the matching **2.2.0** helper from this release.

# Release Notes - v2.1.1

An optional desktop helper provides another way to sign in when Twitch rejects the
embedded browser, as reported in [#148](https://github.com/rangermix/TwitchDropsMiner/issues/148).
The dashboard's embedded browser remains the default.

## Desktop helper fallback

- Select **Use desktop helper** on the sign-in screen, run the helper matching this
  release, and enter your dashboard URL. There is no pairing-code or extra
  dashboard-password step. Access stays open for ten minutes and accepts the first
  helper to connect; **Return to embedded browser** cancels access.
- Downloadable archives cover **Windows x64**, **Linux x64**, **macOS Apple silicon
  (arm64)**, and **macOS Intel (x64)**. Extract the archive and run it on a computer
  with native Chrome, Chromium, or Firefox 143+. `SHA256SUMS` lists the archive checksums.
- Complete Twitch verification in the helper's browser, then close that browser
  instance normally (quit it on macOS). Leave the helper open until it reports success.
  TDM verifies the account and renewal before restoring the dashboard.
- Cancelling, logging out, or restarting TDM closes helper access. Invalidated attempts
  cannot install a delayed session. The helper is no longer needed after successful
  login; renewal continues on the miner. Instructions and errors support all 20 languages.

The helper changes where interactive sign-in happens; it does not guarantee that
Twitch will accept every login. See the
[login guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Authentication#desktop-helper-fallback)
for downloads, browser selection, and recovery.

## Updating

Update to `rangermix/twitch-drops-miner:2.1.1` while preserving your existing data
mount, settings, timezone, and container options. Working saved sessions remain usable;
a new sign-in is needed only when the existing session cannot be restored or renewed.
Helper downloads must match the miner release. The normal dashboard login and
automatic renewal remain available without running a desktop helper.

# Release Notes - v2.1.0

Twitch sign-in now happens inside the TDM dashboard using Chromium included in the
Docker image. The separate desktop login helper is retired.

## Sign in from the dashboard

- When Twitch login is needed, TDM displays its temporary container browser with
  Twitch's sign-in page. Complete any email or two-factor verification, then select
  **Finish sign in**. TDM verifies the session and returns to the normal dashboard.
- Initial sign-in and automatic session renewal use the container's own browsers.
  No desktop browser installation, helper download, pairing ticket, or additional
  VNC port is required.
- **Log out of Twitch** at the bottom of Settings replaces **Allow helper
  connection**. Logging out clears the saved Twitch session and opens a fresh login
  browser while preserving miner settings and dashboard password protection.
- Login controls, instructions, and recovery messages are available in all 20
  supported languages.

## Private browser access

- The browser viewer uses the dashboard's password protection and origin checks.
  Password setup is also available before signing in to Twitch.
- The interactive browser runs under a separate container user. TDM checks that
  private data and logs are inaccessible to that user before starting the viewer.
  Temporary browser profiles and display processes are removed after each attempt.
- Browser retry, logout, container restart, and saved-session migration have
  regression coverage. A saved session from v2.0 remains usable on upgrade.

## Updating

Update to `rangermix/twitch-drops-miner:2.1.0`, preserving your existing data volume.
Set Docker's **TZ** to the timezone of your home internet connection; a mismatch can
cause Twitch to reject browser login. Existing working sessions do not require a
new sign-in.

The standard Docker image includes Chromium and the display components. Its data
and log mounts must enforce Linux directory permissions; a mount that ignores
private permissions cannot open the login viewer. Docker named volumes are an
alternative on such hosts. Source installations need the documented Linux browser
environment. See the [login guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Authentication)
and [dashboard access guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Dashboard-access).

This replaces the desktop-helper path discussed in
[#130](https://github.com/rangermix/TwitchDropsMiner/issues/130),
[#129](https://github.com/rangermix/TwitchDropsMiner/issues/129), and
[#135](https://github.com/rangermix/TwitchDropsMiner/issues/135).

# Release Notes - v2.0.2

The desktop login helper now supports native Firefox and Chromium alongside Chrome,
with a consistent sign-in flow and translated explanations for helper errors.

## Browser support and sign-in

- Automatic selection searches **Chrome → Chromium → Firefox**, using the first
  installed browser. It does not switch browsers after a launch or login failure.
- Select a browser with `--browser chrome`, `--browser chromium` or
  `--browser firefox`. Use `--chrome`, `--chromium` or `--firefox` to specify its
  local executable. Firefox, including ESR, requires version **143 or newer**.
- All three browsers open normally for sign-in. Complete Twitch login and any
  email or two-factor verification, then close all windows of the helper's browser
  instance. On macOS, quit that instance. **Keep the helper open:** it reopens the
  same temporary profile to verify and send the session. Wait for its success message.
- Firefox capture handles Twitch's URL fragments, avoiding a timeout that could
  otherwise occur after the browser showed a signed-in campaign page.
- The helper leaves everyday browser profiles untouched and removes its owned
  temporary profile when finished. Firefox derivatives have not been validated;
  Flatpak and Snap launchers remain unsupported.

Firefox support addresses [#129](https://github.com/rangermix/TwitchDropsMiner/issues/129).
Chromium/Firefox fallback also provides alternatives when Chrome is absent
([#135](https://github.com/rangermix/TwitchDropsMiner/issues/135)).

## Error explanations and recovery

- Helper error codes now include explanations and known recovery steps in all
  20 languages, covering browser discovery, login, capture, server verification,
  uncertain results and cleanup.
- Expired/invalid helper connections and a busy miner have distinct diagnostics.
  Unknown or ambiguous upload results still use receipt recovery without sending
  the session a second time; check TDM before retrying.
- Guidance distinguishes the desktop login browser from Chromium on the miner
  host. Improved explanations do not establish a fix for every server startup,
  renewal or upload failure. See the
  [error reference](https://github.com/rangermix/TwitchDropsMiner/wiki/Troubleshooting#helper-error-code-reference).

## Updating

Update the miner to `rangermix/twitch-drops-miner:2.0.2` and replace your desktop
helper with the matching **2.0.2 executable**. Updating only the miner does not
update the helper. Native archives cover Linux x64, Windows x64, macOS ARM64 and
macOS x64; `SHA256SUMS` contains their checksums.

Preserve your existing data volume. A working saved Twitch session does not need
another login. Run the helper on your desktop or laptop even when TDM runs on a
headless home server or NAS; the miner still uses its own headless Chromium for
renewal. See the [login guide](https://github.com/rangermix/TwitchDropsMiner/wiki/Authentication).

# Release Notes - v2.0.1

This patch improves login-helper cleanup and makes a server-browser startup failure
actionable instead of reporting an unknown login result.

## Login helper fixes

- On Windows, temporary Chrome profiles containing read-only files can now be
  removed. Cleanup stays within the helper's owned profile and preserves unrelated
  files, symlink targets and junction targets.
- If Chrome removes a temporary child during cleanup, the helper retries while the
  profile still exists instead of incorrectly reporting successful deletion.
- A confirmed failure to start Chromium on the miner host now reports
  `SESSION_HELPER_SERVER_BROWSER`. Missing or ambiguous acknowledgements still use
  result recovery without uploading credentials again. Persistent cleanup failures
  remain visible.

These address reproducible causes of the errors reported in
[#128](https://github.com/rangermix/TwitchDropsMiner/issues/128); they do not establish
that every reported login failure has the same cause.

## Setup and recovery guidance

- Clarifies native Chrome discovery on Linux and that Flatpak Chrome and Firefox
  are not currently supported login-helper backends
  ([#130](https://github.com/rangermix/TwitchDropsMiner/issues/130),
  [#129](https://github.com/rangermix/TwitchDropsMiner/issues/129)).
- Explains safe recovery for malformed `data/web_auth.json` dashboard-password
  state ([#132](https://github.com/rangermix/TwitchDropsMiner/issues/132)). Startup
  continues to fail closed; this release does not reset credentials automatically.
- Explains that the dashboard's **Connected** indicator is its connection to TDM,
  not confirmation of Twitch authentication, and lists useful login diagnostics.

## Updating

Update the miner to `rangermix/twitch-drops-miner:2.0.1` and download the matching
**2.0.1 login helper** for your desktop OS and CPU from this release. The helper
changes require replacing the helper executable; updating only Docker is not enough.
Preserve the existing data volume. A working saved Twitch session does not require
another login. Native downloads cover Windows x64, Linux x64, macOS ARM64 and macOS
x64, with archive checksums in `SHA256SUMS`.

# Release Notes - v2.0.0

TDM now uses a desktop login helper for new Twitch logins and renews the session on
the miner host. This is a major release because the previous device-code login and
manual session-import interfaces have been replaced.

## Upgrade from v1.x

1. Stop TDM and back up its existing data directory privately. Keep the same
   `/app/data` volume, including `cookies.jar`, settings, and drop history.
2. Update to `rangermix/twitch-drops-miner:2.0.0` and recreate the container with the
   same data mount. Include `--init --stop-timeout 30 --shm-size 256m`, or use the
   updated Compose configuration.
3. A working Android session is restored automatically. If you used Smart TV login
   in v1.3.1/v1.3.2, your session expired, or TDM asks you to sign in, download the
   **2.0.0 login helper** for your desktop from this release.
4. Enable **Settings → Allow helper connection**, run the helper, enter your TDM
   address, and sign into Twitch in its Chrome window. Wait for confirmed success.

The helper sends the session directly, closes Chrome, and removes its temporary
profile. TDM turns helper access off after acceptance and handles renewal itself;
your desktop can be shut down. Reopen helper access and repeat the login only when
TDM asks for a new session or you want to change accounts.

## Compatibility changes

- Fresh device-code authorization, manual JSON session uploads, and the old pairing
  and standalone renewal endpoints are retired. `TDM_SESSION_IMPORT` is no longer
  used. Remove old browser sidecars and remote-browser configuration.
- The standard Docker image remains Alpine-based and now includes Chromium for
  automatic renewal. Only the dashboard port is exposed; mining requests remain in
  Python. The bundled browser increases the image size.
- Source installations need `chromium` or `chromium-browser` on the miner host's
  `PATH`. Run the source miner on Linux or macOS; on Windows, use Docker Desktop
  with Linux containers. The login helper runs natively on Windows.
- Google Chrome must be installed on the helper desktop. Native helper downloads
  are provided for Windows x64, Linux x64, macOS Apple Silicon, and macOS Intel.

## Other changes

- Accepted helper sessions and renewal state survive restarts. Switching accounts
  clears the previous account's active work and derived state.
- Transient failures of known read-only Twitch queries are retried with bounded
  delays; ambiguous mutations are not replayed.
- The README is shorter, with detailed user guides maintained in `docs/` and the
  [GitHub wiki](https://github.com/rangermix/TwitchDropsMiner/wiki).

See [installation](https://github.com/rangermix/TwitchDropsMiner/wiki/Installation)
and [login and recovery](https://github.com/rangermix/TwitchDropsMiner/wiki/Authentication)
for full instructions. Authentication work is tracked in
[#118](https://github.com/rangermix/TwitchDropsMiner/issues/118).

# Release Notes - v1.3.2

Fixes dashboard connections behind HTTPS reverse proxies with the optional
`PUBLIC_BASE_URL=https://drops.example.com` environment setting. API writes and both
Socket.IO transports validate against that public origin, and HTTPS public URLs set
Secure session cookies even when the backend connection is HTTP or Host is rewritten.

The README and Compose example document configuration and unchanged behavior when the
setting is absent. Existing CSRF and session checks remain enforced. This setting does
not enable forwarded-header trust or change client-IP rate limiting; trusting a proxy
for client IPs remains a separate, explicitly scoped configuration.

Addresses [#106](https://github.com/rangermix/TwitchDropsMiner/issues/106). The missing
Twitch login prompt in that report followed a rejected live dashboard connection;
Socket.IO does not require the `X-TDM-Request` header used for ordinary API writes.

# Release Notes - v1.3.1

Fixes the `KeyError: 'device_code'` crash during fresh Twitch login by using the
Smart TV device authorization client. Existing users may need to authorize the
miner once again at `twitch.tv/activate`; subsequent runs reuse the saved session.

Channel pages continue to use the public Twitch website so the client change does
not break watch-event endpoint discovery. Regression tests cover login, cookie
migration and restoration, and beacon discovery through watch-event submission.

Resolves [#109](https://github.com/rangermix/TwitchDropsMiner/issues/109) through
[#110](https://github.com/rangermix/TwitchDropsMiner/pull/110), with thanks to
[@3lb0z0](https://github.com/3lb0z0) for the client fix.

# Release Notes - v1.3.0

This update brings a massive quality-of-life boost to Twitch Drops Miner, introducing a new drop history tracker, Telegram notifications, and enhanced security features. We've also streamlined the UI to make managing your watch list easier and more reliable than ever.

### 📈 New Features
- **Drop History & CSV Export**: Never lose track of your loot! A new History tab records every claimed drop, complete with stats and the ability to export your data to CSV for easy spreadsheet viewing.
- **Telegram Notifications**: Stay updated on the go—you can now receive instant alerts on Telegram whenever a new drop is successfully claimed.
- **Dashboard Security**: Added an optional password protection layer for your dashboard to keep your settings and mining activity private.
- **Manual Priority Ordering**: You can now manually reorder your "Games to Watch" list using an editable input field to ensure your favorite campaigns get the attention they deserve.

### 🎮 UI & UX Improvements
- **Smarter Game Management**: Adding games is now more intuitive with "smart resolution" that corrects casing automatically, plus new confirmation modals to prevent accidental changes.
- **Selection Safety**: The "Select All" and "Deselect All" actions are now protected, preventing accidental data loss when managing your watch list.
- **Enhanced Input**: Added support for the Enter key when adding games and improved visual styling for priority numbers.

### 🐛 Bug Fixes
- **Special Events Support**: Fixed an issue where Special Events and IRL campaigns weren't being mined correctly.
- **Channel Logic**: Added "dependency-aware" ignore rules and replaced unwatchable fallback channels to ensure the miner stays focused on active, valid streams.
- **Data Cleanup**: Added a "Clear All Cache" recovery action and fixed a bug where repeated "no-campaign" logs cluttered the console.
- **Filtering & Inventory**: Resolved multiple issues regarding inventory synchronization and visibility, ensuring your progress is always accurately tracked.

### 📚 Other Improvements
- **Performance & Stability**: Updated CI workflows to Node 24 and improved internal data handling for the "wanted drop" queue.
- **Localization**: Updated translation keys across all 20 supported languages to ensure the new features are accessible to our global community.
- **Documentation**: Updated contribution guidelines and recognized our wonderful contributors for their hard work on these features!

# Release Notes - v1.2.6

This patch release makes inventory filtering more predictable and keeps version metadata synchronized across source and packaged installations.

### 🐛 Inventory Filter Fixes
- **Finished Campaigns**: Fully claimed campaigns now stay hidden until the **Finished** filter is selected.
- **Not Linked Filtering**: **Not Linked** now narrows the selected campaign statuses instead of broadening them, so combinations such as **Active + Not Linked** behave as expected.
- **Live Completion Updates**: Campaigns disappear as soon as their final drop is claimed instead of waiting for an inventory reload.
- **Settings Compatibility**: Existing saved filter settings migrate safely without unexpectedly restricting the inventory.

### ⚙️ Release Reliability
- **Consistent Versions**: Release automation now updates and validates `src/version.py`, `pyproject.toml`, and `uv.lock` together before publishing a tag or Docker image.
- **Expanded Validation**: Release-script contracts and frontend filter behavior now run in continuous integration.

### 🔗 Issues and Pull Requests
- Resolved [#51](https://github.com/rangermix/TwitchDropsMiner/issues/51) and [#52](https://github.com/rangermix/TwitchDropsMiner/issues/52) in [#79](https://github.com/rangermix/TwitchDropsMiner/pull/79).
- PR #79 supersedes the earlier, closed [#60](https://github.com/rangermix/TwitchDropsMiner/pull/60).
- Release-version consistency and rollback safety were fixed in [#80](https://github.com/rangermix/TwitchDropsMiner/pull/80).

### 🙌 Contributors
- [@rangermix](https://github.com/rangermix) — implementation, migration, tests, and release maintenance.
- [@SimpliAj](https://github.com/SimpliAj) — original Inventory-filter proposal in PR #60.

# Release Notes - v1.2.5

This update brings a major boost to drop progress reliability, a fresh look for your inventory, and significant improvements to the mobile experience. We’ve also streamlined our development pipeline to ensure faster and more stable future updates.

### 🎨 Web Dashboard Improvements
- **Inventory List View**: You can now choose between the classic masonry grid or a new horizontal row layout for your campaigns. Head over to the **Settings** tab to toggle the "Inventory List View" and see your campaign info and drops organized side-by-side.
- **Mobile Responsiveness**: We’ve overhauled the layout for phones and small tablets. The dashboard now gracefully stacks headers, tab bars, and panels, ensuring you can manage your drops on the go without any annoying horizontal scrolling.

### 🛠️ Core Functionality
- **Restored Drop Progress**: We’ve updated how watch events are sent to Twitch. By switching to a direct Spade POST method, we’ve bypassed the broken GraphQL mutation, ensuring your watch time is correctly counted toward those drops again!
- **Streamlined Data Handling**: Removed stale Spade payload caching in the `Stream` module to keep data fresh and prevent potential tracking issues.

### 🐛 Bug Fixes
- **Settings Persistence**: Fixed an issue where the "Inventory List View" checkbox would reset itself due to API model validation; your preferences will now save correctly.
- **UI Scaling**: Fixed overlapping text and squeezed elements on small screens, specifically in the OAuth and campaign card sections.

### 📚 Maintenance & Credits
- **Contributor Automation**: Added new testing and automation tools to speed up our development process and ensure higher code quality.
- **Special Thanks**: A shoutout to **Fengqing Liu** for their contributions to this release!

# Release Notes - v1.2.4

This update ensures compatibility with the latest Twitch systems and modernizes our environment requirements for a smoother experience. We’ve updated essential game directory hashes and bumped our Python requirements to keep the miner running at peak performance.

### 🔄 System Updates
- **Game Directory Hash**: We’ve updated the internal hash for the Game Directory to ensure the miner stays synced with the latest Twitch data, preventing potential connection issues.

### ⚙️ Infrastructure
- **Python Version Requirement**: To take advantage of the latest performance improvements and security patches, we have updated the minimum Python requirement from 3.10 to 3.12. Please make sure to update your local environment to continue using the miner!

### 📚 Documentation
- **README Updates**: The README file has been refreshed to reflect the new Python 3.12+ requirement, making it easier for new users to get started with the correct setup.

# Release Notes - v1.2.3

This update introduces a highly requested custom game management feature and addresses critical stability issues to ensure your drops keep rolling in smoothly. We've also bolstered the application's security and refined our internal processing logic for a more reliable experience.

### 🎮 Game Management
- **Add Custom Games**: You can now manually add your favorite games to the "Games to Watch" list directly from the Settings tab! Use the new search input to find and link any game you want to farm.
- **UI Polish**: We’ve cleaned up the alignment of the games filter search bar to make your settings page look sharper and easier to navigate.

### 🐛 Bug Fixes
- **Twitch Watch Events**: We’ve updated the GQL integration to ensure watch events are tracked correctly, preventing drops from getting stuck.
- **Security Hardening**: Replaced `innerHTML` with safe DOM APIs throughout the frontend to protect the app against XSS vulnerabilities.
- **Rendering Fixes**: Addressed regressions in the UI to ensure everything displays exactly as it should after our security updates.

### ⚙️ Performance & Internal Improvements
- **Optimized Agent Logic**: Simplified our AI agent instructions and updated the Gemini model to provide more efficient and accurate performance.
- **Maintenance**: Cleaned up project configuration files to keep our repository tidy and efficient.

# Release Notes - v1.2.2

This release brings significant enhancements to the core efficiency of the Twitch Drops Miner! We focused on unifying and smartening up the logic that selects games and tracks drops, ensuring your mining time is spent more effectively.

### 🎮 Mining Efficiency & Automation

We've overhauled the core systems responsible for identifying and tracking drops, making the Miner much more reliable and intelligent.

-   **Unified Drop Logic**: The processes for selecting the next game to watch and tracking the expected drop progress have been merged into a single, cohesive system. This means the Miner is now smarter and more consistent about identifying active campaigns, reducing unnecessary stream switching and ensuring maximum drop uptime.

### 📚 Under the Hood Improvements

These changes are focused on stability and future development, but they ensure your application runs smoothly.

-   **Refactored Settings Manager**: The internal framework for managing your configurations and settings has been completely refactored. This update significantly improves the stability and reliability of your saved preferences and prepares the Miner for more advanced customization options in upcoming releases.
-   **Code Maintenance**: General code cleanup and formatting were performed to improve overall code quality and maintainability.

# Release Notes - v1.2.1

We've released v1.2.1 focused entirely on making your drop mining more reliable and robust. This crucial stability update ensures the Miner continues to track drops consistently, even when Twitch makes minor, behind-the-scenes adjustments to its tracking URLs.

### 🐛 Bug Fixes

-   **Enhanced Drop Tracking Stability**: We've relaxed the internal logic (regex) used to identify official Twitch drop tracking URLs.
    *   **Why you'll like it**: This means the Miner is now much more resilient to minor changes on Twitch's platform. If Twitch slightly alters how their drop URLs look, your mining won't break, ensuring consistent and reliable drop accumulation.

### 📚 Under the Hood Improvements

-   **Internal Configuration Cleanup**: Removed unnecessary internal developer configurations and identifiers. This keeps the application code tidy and focused on core drop mining functionality.

# Release Notes - v1.2.0

This release brings a major overhaul to the dashboard, making drop management much cleaner and more intuitive. We've also introduced automated update checks and powerful new filtering options to help you prioritize your farming efforts!

### 🌍 Dashboard Overhaul & Drop Prioritization

We completely redesigned the core dashboard elements to make managing your wanted drops faster and more visually appealing.

-   **Wanted Drops Queue Redesign**: The 'Wanted Drops Queue' now features a beautiful, responsive card-based masonry layout. Organizing your priority drops is easier and looks fantastic!
-   **New Benefit Filters**: Stop mining clutter! You can now easily filter your drop lists based on the specific type of reward you want (e.g., Item, Badge, Currency, etc.) directly in the settings.
-   **Game Grouping**: Drops in the Wanted Queue are now automatically grouped by their associated game, giving you a clearer, organized overview of what you are currently mining for.
-   **Smarter Inventory Cards**: Inventory cards now support variable heights, resulting in a cleaner dashboard layout and better use of screen space.

### ⚙️ Utility & Infrastructure

We added crucial quality-of-life features to keep you informed and provide more flexibility.

-   **Automated Update Checker**: The app now features a persistent footer displaying the current version. It automatically checks GitHub for the latest release and alerts you instantly with a visible indicator and link if an update is available. No more manual checking!
-   **Proxy Support**: Added initial support and verification logic for using proxies, enhancing flexibility for advanced users who require customized network setups.

### 📚 Maintenance & General Improvements

-   **Translation Updates**: We have updated and improved several translations across the application for better localization and accuracy.
-   **Repository Links**: Updated internal and external links to the correct repository owner.
-   **UI Polish**: Minor alignment and styling fixes, including updating the favicon to use a transparent background.

# Release Notes - v1.1.6

We've released a small but important update focusing on quality of life and core application stability. This version ensures better synchronization reliability and adds a helpful visual indicator for easier navigation.

### ✨ Quality of Life Improvements
This small visual tweak makes managing your drops much smoother!

- **New Tab Icon (Favicon)**: We've added a custom favicon to the browser tab bar! Now you can easily identify your Twitch Drops Miner instance among the dozens of browser tabs you inevitably have open. No more hunting for the right window!

### 🐛 Bug Fixes
- **Core Synchronization Stability**: Implemented an important sync fix to improve the reliability and accuracy of drop tracking. This ensures the application maintains better stability, especially during long mining sessions.

# Release Notes - v1.1.5

Version 1.1.5 delivers significant advancements in network configuration and inventory management, introducing robust proxy support for advanced users and powerful new filters to help you sort through your earned drops faster than ever.

### 🌍 Advanced Connectivity & Infrastructure

This release introduces major improvements for users needing specialized network configurations, making your mining setup more flexible and reliable.

*   **Full Proxy Support**: You can now configure and utilize proxies within the application. This is ideal for managing multiple accounts or ensuring connection stability.
*   **Proxy Verification**: New built-in verification ensures your configured proxy is working correctly *before* you start mining, saving you valuable time and troubleshooting effort.

### 🎁 Inventory & Filtering Upgrades

We’ve made it easier to focus on the drops that matter most to you by adding granular filtering options to your inventory view.

*   **Drop Benefit Type Filters**: You can now filter your earned drops based on their specific benefit type (e.g., currency, in-game items, beta access, etc.). Quickly find exactly what you’ve earned without scrolling through unrelated loot!

### 📚 Setup & Configuration

These changes primarily benefit users running the application via Docker or `docker-compose`.

*   **Improved Docker Compose Example**: The provided example configuration has been updated to include necessary logging features and timezone settings, ensuring easier setup and better debugging capabilities right out of the box.

# Release Notes - v1.1.4

release automation fix only.

We've completely overhauled the Inventory tab in v1.1.3, introducing powerful new filtering options and significant visual upgrades to help you track your drops faster and more efficiently. This update makes managing your active campaigns and identifying required linking actions much clearer.

### 🎮 Advanced Tracking & Filtering

This release introduces comprehensive tools to help you quickly sort through your Twitch drops inventory.

-   **Advanced Game Filtering**: Need to find all drops for a specific game? Our new multi-select dropdown allows you to filter campaigns by game title. It features live search, easy tag removal, and keyboard navigation for speed.
-   **Campaign Status Filters**: Quickly narrow down your view using new status filters, including **Active**, **Not Linked**, **Upcoming**, **Expired**, and **Finished**. Filter selections are now saved across sessions.

### 🌍 Inventory Visual Overhaul

We've packed more critical information directly onto your inventory cards, making them cleaner and easier to read at a glance.

-   **Account Linking Status**: Campaign cards now feature clear visual badges in the top right corner. See **LINKED** (green) or **NOT LINKED** (orange) instantly. If an account isn't linked, the badge and a new button provide a direct link to the setup page.
-   **Detailed Benefit Display**: Rewards are no longer displayed as a simple grid of icons. Each benefit is now listed on its own line, showing the associated icon, the full name, and the item type (e.g., *In-Game Currency (CURRENCY)*).
-   **Game Icons & Timing**: We added game box art icons next to the campaign title for faster visual identification. Below the status, you'll find contextual timing information (start or end time) formatted correctly for your local timezone.

### 🐛 Bug Fixes

-   **Log Persistence**: Fixed an issue related to log file permissions, ensuring that persistent logging is reliable and your historical data is saved correctly across restarts.

### 📚 Performance & Infrastructure

-   **Slimmer Docker Image**: For users running the Miner via Docker, we have optimized the underlying base image, reducing the overall size to less than 1/10th of the previous version. This means faster deployments and less resource usage!
-   **Improved Logging**: Console logs now include the date and timezone, making it significantly easier for users and developers to debug and track events accurately.

# Release Notes - v1.1.3

We've completely overhauled the Inventory tab in v1.1.3, introducing powerful new filtering options and significant visual upgrades to help you track your drops faster and more efficiently. This update makes managing your active campaigns and identifying required linking actions much clearer.

### 🎮 Advanced Tracking & Filtering

This release introduces comprehensive tools to help you quickly sort through your Twitch drops inventory.

-   **Advanced Game Filtering**: Need to find all drops for a specific game? Our new multi-select dropdown allows you to filter campaigns by game title. It features live search, easy tag removal, and keyboard navigation for speed.
-   **Campaign Status Filters**: Quickly narrow down your view using new status filters, including **Active**, **Not Linked**, **Upcoming**, **Expired**, and **Finished**. Filter selections are now saved across sessions.

### 🌍 Inventory Visual Overhaul

We've packed more critical information directly onto your inventory cards, making them cleaner and easier to read at a glance.

-   **Account Linking Status**: Campaign cards now feature clear visual badges in the top right corner. See **LINKED** (green) or **NOT LINKED** (orange) instantly. If an account isn't linked, the badge and a new button provide a direct link to the setup page.
-   **Detailed Benefit Display**: Rewards are no longer displayed as a simple grid of icons. Each benefit is now listed on its own line, showing the associated icon, the full name, and the item type (e.g., *In-Game Currency (CURRENCY)*).
-   **Game Icons & Timing**: We added game box art icons next to the campaign title for faster visual identification. Below the status, you'll find contextual timing information (start or end time) formatted correctly for your local timezone.

### 🐛 Bug Fixes

-   **Log Persistence**: Fixed an issue related to log file permissions, ensuring that persistent logging is reliable and your historical data is saved correctly across restarts.

### 📚 Performance & Infrastructure

-   **Slimmer Docker Image**: For users running the Miner via Docker, we have optimized the underlying base image, reducing the overall size to less than 1/10th of the previous version. This means faster deployments and less resource usage!
-   **Improved Logging**: Console logs now include the date and timezone, making it significantly easier for users and developers to debug and track events accurately.

# Release Notes - v1.1.2

This release focuses heavily on international accessibility, bringing comprehensive language support to the entire application. We've also included several minor fixes and internal cleanups to keep the miner running smoothly.

### 🌍 Localization & Language

We've completely overhauled the translation system to ensure a seamless experience for users worldwide.

- **Full Language Coverage**: Thanks to a massive effort, the application now features full, high-quality translations across all screens and features.
- **Settings Clarity**: We fixed a small issue where translations in the General Settings menu were not displaying correctly, ensuring your preferences are clear no matter your chosen language.

### 🐛 Bug Fixes

A few minor issues have been squashed to improve overall stability and user experience.

- **Repository Link**: We corrected the link pointing to the project repository within the application, ensuring users can easily find the source code or support page.

### 📚 Quality of Life & Maintenance

- **Branding Update**: Implemented minor internal name changes for better consistency.
- **Code Optimization**: Removed several pieces of unused code structure, helping to keep the application lean and efficient.

# Release Notes - v1.1.1

We're excited to roll out v1.1.1, a major update focused entirely on making Twitch Drops Miner accessible to users around the globe by introducing comprehensive internationalization (i18n) support and dynamic language switching. This release also brings crucial bug fixes for stability and cleaner code under the hood.

## For 1.1.0

### 🌍 Global Language Support (i18n)

This update introduces full multi-language support, allowing you to use the Web GUI in your preferred language without needing a browser translation tool.

- **Dynamic Language Switching**: You can now instantly switch the language of the Web GUI from the settings panel, and the application will update all text immediately without requiring a restart.
- **Comprehensive GUI Translation**: Nearly every piece of text, setting, button, and label in the application now supports native translation, including the specific "Games to Watch" settings.
- **Improved Selector Placement**: The language selector is now conveniently located in the top-right banner area for easy access.

### 🐛 Bug Fixes

We squashed several annoying issues to ensure a smoother, more reliable experience, especially when dealing with the new language features.

- **Language Persistence Fixed**: Previously, your selected language might not have saved correctly after closing and reopening the application. Your language setting will now persist across sessions.
- **Special Character Handling**: Fixed an issue where game names containing special characters (like accents or symbols) were not being properly handled or displayed, ensuring accurate drop mining visibility.
- **Help Tab Duplication**: Resolved a bug where switching languages caused content in the Help tab to duplicate, leading to messy, repeated text.

### 📚 Code Cleanup & Optimization

While these changes are mostly internal, they result in a faster, more stable application and set the groundwork for future features.

- **Modernized Translation Engine**: We completely refactored the internal translation system (Translator class) to be faster, cleaner, and easier to maintain.
- **Client Code Cleanup**: Removed unused or legacy code components, including the `ReloadRequest` exception, leading to a lighter, more efficient client application.

## For 1.1.1

Workflow fix and upgrade
