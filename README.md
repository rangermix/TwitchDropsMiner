# Twitch Drops Miner

Automatically earn timed Twitch Drops without downloading stream video or audio.
Mining reads playlist metadata and checks segment response headers to keep bandwidth low.

<p align="center">
  <a href="https://github.com/rangermix/TwitchDropsMiner/stargazers"><img src="https://img.shields.io/github/stars/rangermix/TwitchDropsMiner?style=for-the-badge&color=yellow" alt="GitHub stars"></a>
  <a href="https://github.com/rangermix/TwitchDropsMiner/releases"><img src="https://img.shields.io/github/v/release/rangermix/TwitchDropsMiner?style=for-the-badge&color=brightgreen" alt="Latest release"></a>
  <a href="https://hub.docker.com/r/rangermix/twitch-drops-miner"><img src="https://img.shields.io/docker/pulls/rangermix/twitch-drops-miner?style=for-the-badge&color=blue" alt="Docker pulls"></a>
  <a href="https://github.com/rangermix/TwitchDropsMiner/blob/main/LICENSE"><img src="https://img.shields.io/github/license/rangermix/TwitchDropsMiner?style=for-the-badge&color=orange" alt="License"></a>
</p>

TDM discovers eligible campaigns, selects live channels, and tracks and claims rewards
from a web dashboard. Docker is the only supported way to deploy the miner: use the
published image or build one from the repository. This hobby project supports
personal use on your own hardware and home network. Running the miner directly
with Python, third-party hosting, and services operated for other users are not supported.

![Twitch Drops Miner web dashboard in light and dark mode](./screenshot.png)

- Choose and prioritize games, or let TDM discover available campaigns.
- With an image built from the latest source,
  [show current drop progress on another dashboard](docs/usage.md#show-mining-progress-on-another-dashboard).
- [Mine other eligible games as fallback](docs/usage.md#choose-games-and-priorities)
  and exclude games by name. Games in your Mining list always take priority.
  Source builds let you [watch an excluded game once](docs/usage.md#channels-and-manual-selection).
- [Reorder the wanted queue on Main](docs/usage.md#change-the-queue-order-temporarily)
  until restart, without changing your saved Mining list. Channel selection follows
  this order among campaigns the channel can earn. In v2.5.0, queue rows also show
  reward artwork and live drop progress.
  Starting in v2.6.0, the queue's information button explains which ordering rules apply.
- Track campaigns and rewards, and ignore drops you do not want. If Twitch cannot
  refresh the inventory, TDM keeps the last complete list and retries automatically.
  If a claim reply is unreadable, TDM checks fresh inventory before retrying the claim.
- In images with this feature, keep the default automatic claiming or
  [choose when to claim drops yourself](docs/usage.md#choose-when-to-claim-drops).
  If Twitch refuses a claim after an inventory refresh, TDM moves on to other eligible drops.
- Starting in v2.7.0, track [watch-based Open Reward Campaigns](docs/troubleshooting.md#no-campaigns-or-no-progress)
  and see how many times you have earned a repeat reward. Builds with artwork fallback
  show a reward banner or campaign image when the thumbnail is missing. Builds with
  game-specific rewards follow Twitch's streamer restrictions within the 199-channel limit.
- Skip channels while Twitch reports an active ban, including temporary bans.
- [Rank channels and prefer languages or tags](docs/usage.md#channel-preferences)
  when streams offer the same drops. Streams with missing tags stay eligible.
  You can also prefer [followed channels](docs/usage.md#prefer-channels-you-follow) or
  [smaller streams](docs/usage.md#prefer-small-streamers).
- In source builds, [watch channels you list](docs/usage.md#watch-your-own-channels-while-idle)
  while no drop can be mined. This is off by default and skips confirmed bans.
  Twitch may still credit drops for excluded games, and your automatic claiming
  settings apply.
  A separate [chat option](docs/usage.md#join-chat-while-idle-watching) can make
  your name visible in chat without posting messages. You can also opt in to
  [joining raids](docs/usage.md#join-raids-while-idle-watching) without switching channels.
  [Automatic predictions](docs/usage.md#automatic-channel-point-predictions) are off
  by default. They spend channel points, which you can lose.
- Sign in inside the dashboard; TDM saves and renews your session automatically.
- Review [claims recorded by TDM](docs/usage.md#drop-history), export them to CSV, and set up
  [Telegram or Discord alerts](docs/notifications.md) for claims, new versions and optional mining reminders.
  History keeps claims even when Twitch omits a reward name.
  Discord claim alerts include reward artwork when available. Refreshing inventory
  does not repeat alerts for regular drops already claimed in the same session.
  Images built from the latest source can send Discord alerts to
  [an existing forum thread](docs/notifications.md#discord-webhook-setup).
- Manage everything from a web dashboard with optional password protection.
- Set daily [mining hours](docs/usage.md#mining-hours) in the miner’s local timezone.
- [Pause mining](docs/usage.md#pause-mining) for 10 minutes, an hour, until tomorrow,
  or until you resume, for example while you watch Twitch yourself. Fixed durations
  use elapsed time; tomorrow means the miner's next local midnight. Restarting TDM
  clears the pause, and already-earned rewards can still be claimed while paused.
  Reconnecting to the same running miner keeps its latest pause state.

Rejected settings requests and failed saves keep your previous settings.
If a change fails while the dashboard is loading, wait for your saved settings to appear and try again.
If startup stops, [repair unreadable settings](docs/troubleshooting.md#unreadable-settings) before restarting.
TDM rechecks known drop windows between [inventory refreshes](docs/usage.md#connection-and-refresh-settings).
New campaigns still need a refresh.

In v2.4.0, Settings groups controls into **General**, **Mining**, **Games**,
**Notifications**, and **Account & Maintenance**. The **Pause** menu stops watching
temporarily; it resets on restart and leaves earned reward claims available.

The redesigned dashboard's **Now Watching** card offers **Show thumbnail**, off on
each page load. When enabled, it shows a Twitch JPEG thumbnail, refreshed on channel
updates at most once per minute. It does not play video or audio. The header adapts to
longer translations, grouping account controls and navigation on smaller screens.
Hover over shortened account or renewal text to read it in full. This dashboard change
is included in the published releases.
In source builds, select the **Now Watching** channel name to open it on Twitch in a new tab.
On reconnect, the dashboard refreshes both channels and inventory, removing entries
that disappeared while you were offline. If an inventory update stops partway through,
the dashboard keeps the campaigns already loaded. Viewer counts update together every
few seconds. Late claims no longer replace the drop you are watching.

Inventory has expandable campaigns, card/list view buttons and **Add to mining list** for linked games
not yet selected. Enabling the unlinked-campaign override also offers it on unlinked cards.
In source builds, [**Group by game**](docs/usage.md#inventory-and-the-wanted-queue)
combines a game's campaigns into one card and remembers your choice independently of card/list view.
[**Ignore campaign**](docs/usage.md#ignore-a-single-campaign) lets you skip or restore one campaign
even while paused. Your claim settings still apply.
Campaign details appear once, with matching linked/unlinked card layouts.
Choose **All / Linked / Not Linked** to filter campaigns by account link.
Inventory tells you in your language when no campaigns match. Use **Clear Filters**
to reset your search and filters. **Settings → Mining** has a
default-off option to mine campaigns reported as Not Linked; read its warning and
check Twitch progress. Automatic claims for game rewards wait for Twitch to report
the campaign as linked. See the [dashboard guide](docs/usage.md#account-link-override).

In v2.5.0, the connection indicator and language selector share a height, and the
Inventory toolbar aligns with its search field. Long translated button labels can
wrap on narrow screens.

**Settings → Games → Mining list** marks each game as **LINKED** or **NOT LINKED** from your
inventory, lists linked games first in **Available Games**, can filter by link status,
and offers **Select Linked** to add every linked game at once. If a search matches
only a longer title, you can choose the original instead of the sequel. See
[Choose games and priorities](docs/usage.md#choose-games-and-priorities).

TDM ignores progress-poll responses superseded by newer campaign observations
or inventory reloads. Fresh Twitch readings can still correct local progress.
See [progress troubleshooting](docs/troubleshooting.md#no-campaigns-or-no-progress)
if TDM temporarily skips a drop after repeated estimates.

Use **Settings → Account & Maintenance → Dump diagnosis data** for bug reports. It saves
deidentified miner state and recent sanitized API responses in your data volume;
see [diagnosis data](docs/troubleshooting.md#save-diagnosis-data).

TDM checks active Drop progress about once a minute while successfully watching,
including when a reward still has substantial watch time remaining.
Starting in v2.9.0, TDM can try another eligible channel after ten minutes of
[unchanged progress](docs/troubleshooting.md#unchanged-drop-progress) reported by
Twitch. It can return if the new channel fails. This does not override a manual pick.
When a stream ends, TDM looks for another eligible channel. In
[Manual Mode](docs/usage.md#channels-and-manual-selection), it tries the selected game first.
While an automatic claim is the last step to unlock the next drop, TDM keeps the game
eligible. If you [rank reward types](docs/usage.md#reward-types), TDM uses the next
drop's type and deadline to rank the campaign.

## Quick start

With Docker installed, choose one setup below. Shell examples use Bash
(Linux, macOS, or WSL).

Docker images since v2.6.0 include an init process to clean up exited child processes.
The examples retain `--init` and `init: true` for compatibility with v2.5.0 and older
images.

### Docker run

Pull and start the published image:

```bash
docker pull rangermix/twitch-drops-miner:2.9.3
docker run -d \
  --name twitch-drops-miner --init --stop-timeout 30 --shm-size 256m \
  -p 8080:8080 -e TZ=Australia/Sydney \
  -v "${PWD}/data:/app/data" \
  --restart unless-stopped \
  rangermix/twitch-drops-miner:2.9.3
```

### Docker Compose

For a new installation, create a dedicated folder and save this as `compose.yaml`
inside it. Set `TZ` to your home internet connection's timezone:

```yaml
services:
  twitch-drops-miner:
    image: rangermix/twitch-drops-miner:2.9.3
    container_name: twitch-drops-miner
    init: true
    stop_grace_period: 30s
    shm_size: 256m
    ports:
      - "8080:8080"
    volumes:
      - ./data:/app/data
      - ./logs:/app/logs
    environment:
      TZ: Australia/Sydney
    restart: unless-stopped
```

From that folder, pull and start the image:

```bash
docker compose pull && docker compose up -d
```

For either setup, open <http://localhost:8080>, or `http://YOUR-SERVER:8080` from
another device on your home network. Host names not covered by the
[allowed host names](docs/dashboard-access.md#allowed-host-names) need `ALLOWED_HOSTS`.
The `PUBLIC_BASE_URL` host needs no extra entry, even if it ends in a dot.
Keep the `data` directory when updating.
See the [installation guide](docs/installation.md) for Compose management, local
Docker builds, and [moving from a direct Python run to Docker](docs/installation.md#move-a-direct-python-installation-to-docker).

## Sign in

1. Open the dashboard. When Twitch login is required, TDM shows its container browser
   and the Twitch sign in page automatically.
2. Sign in and complete Twitch verification, then select **Finish sign in**.
   Chromium may close automatically a few seconds after login. Firefox requires **Finish sign in** or closing its window.
   Password saving is disabled. Expand **Copy and paste** to transfer text to or from the browser.
3. TDM verifies your account and campaign access, saves the session, and returns to
   the normal dashboard. Select your games there.

You can close and reopen the dashboard tab during sign in; the container browser
keeps running until the attempt finishes or times out.

Set Docker’s `TZ` to match your home internet connection’s timezone; change
`Australia/Sydney` in the example as needed. Browsers and the temporary display are
included in the image. TDM prefers Firefox for sign-in and uses Chromium
for renewal. Your everyday browser profile is separate.
TDM renews the session automatically using a private verification browser, separate
from the sign-in viewer. The dashboard shows [renewal status](docs/authentication.md)
separately from sign-in errors.
The saved proxy also applies to verification and renewal. See
[proxy routing](docs/authentication.md#proxy-routing) for SOCKS5 support in v2.9.0.
**Settings → Account & Maintenance → Log out of Twitch** clears this miner’s session
and opens sign in again for account replacement.
See [authentication](docs/authentication.md) and [troubleshooting](docs/troubleshooting.md).
If Twitch rejects the embedded browser, select **Use desktop helper** and run the
matching Windows, Linux, or macOS helper with your dashboard address. The first helper
to connect is accepted during a ten-minute window; no pairing code is needed.
Keep the helper open until it finishes removing its temporary browser profile.
See [desktop helper downloads and steps](docs/authentication.md#desktop-helper-fallback).
HTTPS verification is on by default. For a self-signed dashboard certificate, v2.5.0
helpers accept `--ca-file`. The unsafe `--insecure` alternative is limited to private
or loopback HTTPS destinations. See [helper HTTPS](docs/authentication.md#helper-https-certificates).
For rejected helper logins, report the fixed error code and a redacted miner log;
see [helper diagnostics](docs/troubleshooting.md#helper-login-error-codes).

Keep session data directories private. On Windows, credential files inherit the
directory's access permissions (ACLs); Unix file-mode numbers do not verify those
permissions. On Linux/macOS, session files use owner-only permissions.

## Updating Docker

### With docker run

For the `docker run` setup above, run this from the **same folder** so `${PWD}/data`
still points to your existing data. Keep your own timezone and any custom container
name, ports, mounts, or environment options when adapting the commands.
Review the [release notes](https://github.com/rangermix/TwitchDropsMiner/releases) first.

```bash
docker pull rangermix/twitch-drops-miner:latest &&
docker stop --timeout 30 twitch-drops-miner &&
docker rm twitch-drops-miner &&
docker run -d \
  --name twitch-drops-miner --init --stop-timeout 30 --shm-size 256m \
  -p 8080:8080 -e TZ=Australia/Sydney \
  -v "${PWD}/data:/app/data" \
  --restart unless-stopped \
  rangermix/twitch-drops-miner:latest
```

This replaces the container while keeping the mounted data. `latest` selects the
current stable image when you pull; it does not update automatically. To choose a
specific release, replace `latest` in both places with its version tag.

### With Docker Compose

For the published-image setup above, change the `image:` tag in `compose.yaml` to
the release you want, or use `latest`. From the folder containing that file, run:

```bash
docker compose pull && docker compose up -d
```

For the repository's source-building `docker-compose.yml`, run this from your
original Git clone on the branch you intend to update:

```bash
git pull --ff-only && docker compose up -d --build
```

This builds that branch's source, which may be newer than the published release, and
reuses the configured data/log mounts. For named volumes, custom Compose files, and
backup guidance, see [detailed update steps](docs/installation.md#persistent-data-and-upgrades).

## User guides

Browse the [GitHub wiki](https://github.com/rangermix/TwitchDropsMiner/wiki) or read the
same guides in [docs](docs/README.md):

- [Installation and updates](docs/installation.md)
- [Twitch login and recovery](docs/authentication.md)
- [Games, campaigns, inventory, and history](docs/usage.md)
- [Dashboard password and reverse proxies](docs/dashboard-access.md)
- [Telegram and Discord notifications](docs/notifications.md)
- [Troubleshooting](docs/troubleshooting.md)
- [Credits](docs/credits.md) and [MIT license](LICENSE)

## Help and contributions

Search [existing issues](https://github.com/rangermix/TwitchDropsMiner/issues) before
reporting a problem. Use the [bug-report form](https://github.com/rangermix/TwitchDropsMiner/issues/new?template=bug_report.yml)
with the running app version, hosting environment, reproduction steps, and redacted evidence.
See [CONTRIBUTING.md](CONTRIBUTING.md) for bug reports, translations,
development and proposals for idle watching or channel points.
CI lint and type checks target Python 3.12.
CI lint checks validate source without rewriting it.
This fork uses AI-assisted development with automated checks and
independent review. Agents acknowledge work in the relevant issue or PR before starting
and post the outcome there when work ends or pauses.

Visual dashboard PRs require redacted screenshots, with before/after views when an
existing screen changes; see [contribution guidance](CONTRIBUTING.md#5-submit-clear-evidence-and-follow-through).

Based on [DevilXD/TwitchDropsMiner](https://github.com/DevilXD/TwitchDropsMiner).
See [credits](docs/credits.md) for the original project and translation contributors.
You can support this fork by [starring it](https://github.com/rangermix/TwitchDropsMiner)
or [buying the maintainer a coffee](https://buymeacoffee.com/rangermix).

## Contributors

GitHub credits pull request authors here after their changes are merged.

<details>
<summary>People who contributed merged pull requests</summary>

<!-- contributors:start -->
| Contributor | Merged pull requests |
| --- | --- |
| [@0zLloen](https://github.com/0zLloen) | [#152](https://github.com/rangermix/TwitchDropsMiner/pull/152) · [#185](https://github.com/rangermix/TwitchDropsMiner/pull/185) · [#191](https://github.com/rangermix/TwitchDropsMiner/pull/191) · [#188](https://github.com/rangermix/TwitchDropsMiner/pull/188) · [#192](https://github.com/rangermix/TwitchDropsMiner/pull/192) · [#193](https://github.com/rangermix/TwitchDropsMiner/pull/193) · [#194](https://github.com/rangermix/TwitchDropsMiner/pull/194) · [#186](https://github.com/rangermix/TwitchDropsMiner/pull/186) · [#189](https://github.com/rangermix/TwitchDropsMiner/pull/189) · [#175](https://github.com/rangermix/TwitchDropsMiner/pull/175) · [#176](https://github.com/rangermix/TwitchDropsMiner/pull/176) · [#202](https://github.com/rangermix/TwitchDropsMiner/pull/202) · [#200](https://github.com/rangermix/TwitchDropsMiner/pull/200) · [#201](https://github.com/rangermix/TwitchDropsMiner/pull/201) · [#204](https://github.com/rangermix/TwitchDropsMiner/pull/204) · [#207](https://github.com/rangermix/TwitchDropsMiner/pull/207) · [#216](https://github.com/rangermix/TwitchDropsMiner/pull/216) · [#222](https://github.com/rangermix/TwitchDropsMiner/pull/222) · [#215](https://github.com/rangermix/TwitchDropsMiner/pull/215) · [#226](https://github.com/rangermix/TwitchDropsMiner/pull/226) · [#224](https://github.com/rangermix/TwitchDropsMiner/pull/224) · [#223](https://github.com/rangermix/TwitchDropsMiner/pull/223) · [#209](https://github.com/rangermix/TwitchDropsMiner/pull/209) · [#237](https://github.com/rangermix/TwitchDropsMiner/pull/237) · [#229](https://github.com/rangermix/TwitchDropsMiner/pull/229) · [#250](https://github.com/rangermix/TwitchDropsMiner/pull/250) · [#247](https://github.com/rangermix/TwitchDropsMiner/pull/247) · [#248](https://github.com/rangermix/TwitchDropsMiner/pull/248) · [#244](https://github.com/rangermix/TwitchDropsMiner/pull/244) · [#245](https://github.com/rangermix/TwitchDropsMiner/pull/245) · [#261](https://github.com/rangermix/TwitchDropsMiner/pull/261) · [#246](https://github.com/rangermix/TwitchDropsMiner/pull/246) · [#249](https://github.com/rangermix/TwitchDropsMiner/pull/249) |
| [@3lb0z0](https://github.com/3lb0z0) | [#110](https://github.com/rangermix/TwitchDropsMiner/pull/110) |
| [@andreluisfc](https://github.com/andreluisfc) | [#76](https://github.com/rangermix/TwitchDropsMiner/pull/76) |
| [@birdhimself](https://github.com/birdhimself) | [#41](https://github.com/rangermix/TwitchDropsMiner/pull/41) |
| [@brk275](https://github.com/brk275) | [#171](https://github.com/rangermix/TwitchDropsMiner/pull/171) · [#172](https://github.com/rangermix/TwitchDropsMiner/pull/172) · [#179](https://github.com/rangermix/TwitchDropsMiner/pull/179) · [#197](https://github.com/rangermix/TwitchDropsMiner/pull/197) · [#195](https://github.com/rangermix/TwitchDropsMiner/pull/195) · [#270](https://github.com/rangermix/TwitchDropsMiner/pull/270) · [#269](https://github.com/rangermix/TwitchDropsMiner/pull/269) · [#268](https://github.com/rangermix/TwitchDropsMiner/pull/268) · [#271](https://github.com/rangermix/TwitchDropsMiner/pull/271) |
| [@capkz](https://github.com/capkz) | [#70](https://github.com/rangermix/TwitchDropsMiner/pull/70) |
| [@Dolverin](https://github.com/Dolverin) | [#142](https://github.com/rangermix/TwitchDropsMiner/pull/142) |
| [@EthanBlazkowicz](https://github.com/EthanBlazkowicz) | [#33](https://github.com/rangermix/TwitchDropsMiner/pull/33) · [#196](https://github.com/rangermix/TwitchDropsMiner/pull/196) |
| [@Frollir](https://github.com/Frollir) | [#235](https://github.com/rangermix/TwitchDropsMiner/pull/235) |
| [@Klages](https://github.com/Klages) | [#94](https://github.com/rangermix/TwitchDropsMiner/pull/94) · [#95](https://github.com/rangermix/TwitchDropsMiner/pull/95) · [#183](https://github.com/rangermix/TwitchDropsMiner/pull/183) · [#276](https://github.com/rangermix/TwitchDropsMiner/pull/276) |
| [@Knight-sys](https://github.com/Knight-sys) | [#3](https://github.com/rangermix/TwitchDropsMiner/pull/3) |
| [@qfmc7040](https://github.com/qfmc7040) | [#231](https://github.com/rangermix/TwitchDropsMiner/pull/231) |
| [@rangermix](https://github.com/rangermix) | [#1](https://github.com/rangermix/TwitchDropsMiner/pull/1) · [#2](https://github.com/rangermix/TwitchDropsMiner/pull/2) · [#7](https://github.com/rangermix/TwitchDropsMiner/pull/7) · [#8](https://github.com/rangermix/TwitchDropsMiner/pull/8) · [#9](https://github.com/rangermix/TwitchDropsMiner/pull/9) · [#13](https://github.com/rangermix/TwitchDropsMiner/pull/13) · [#20](https://github.com/rangermix/TwitchDropsMiner/pull/20) · [#24](https://github.com/rangermix/TwitchDropsMiner/pull/24) · [#29](https://github.com/rangermix/TwitchDropsMiner/pull/29) · [#32](https://github.com/rangermix/TwitchDropsMiner/pull/32) · [#45](https://github.com/rangermix/TwitchDropsMiner/pull/45) · [#74](https://github.com/rangermix/TwitchDropsMiner/pull/74) · [#79](https://github.com/rangermix/TwitchDropsMiner/pull/79) · [#80](https://github.com/rangermix/TwitchDropsMiner/pull/80) · [#84](https://github.com/rangermix/TwitchDropsMiner/pull/84) · [#86](https://github.com/rangermix/TwitchDropsMiner/pull/86) · [#88](https://github.com/rangermix/TwitchDropsMiner/pull/88) · [#93](https://github.com/rangermix/TwitchDropsMiner/pull/93) · [#89](https://github.com/rangermix/TwitchDropsMiner/pull/89) · [#90](https://github.com/rangermix/TwitchDropsMiner/pull/90) · [#91](https://github.com/rangermix/TwitchDropsMiner/pull/91) · [#92](https://github.com/rangermix/TwitchDropsMiner/pull/92) · [#104](https://github.com/rangermix/TwitchDropsMiner/pull/104) · [#105](https://github.com/rangermix/TwitchDropsMiner/pull/105) · [#116](https://github.com/rangermix/TwitchDropsMiner/pull/116) · [#119](https://github.com/rangermix/TwitchDropsMiner/pull/119) · [#120](https://github.com/rangermix/TwitchDropsMiner/pull/120) · [#124](https://github.com/rangermix/TwitchDropsMiner/pull/124) · [#125](https://github.com/rangermix/TwitchDropsMiner/pull/125) · [#126](https://github.com/rangermix/TwitchDropsMiner/pull/126) · [#127](https://github.com/rangermix/TwitchDropsMiner/pull/127) · [#131](https://github.com/rangermix/TwitchDropsMiner/pull/131) · [#133](https://github.com/rangermix/TwitchDropsMiner/pull/133) · [#145](https://github.com/rangermix/TwitchDropsMiner/pull/145) · [#146](https://github.com/rangermix/TwitchDropsMiner/pull/146) · [#149](https://github.com/rangermix/TwitchDropsMiner/pull/149) · [#153](https://github.com/rangermix/TwitchDropsMiner/pull/153) · [#154](https://github.com/rangermix/TwitchDropsMiner/pull/154) · [#159](https://github.com/rangermix/TwitchDropsMiner/pull/159) · [#160](https://github.com/rangermix/TwitchDropsMiner/pull/160) · [#161](https://github.com/rangermix/TwitchDropsMiner/pull/161) · [#164](https://github.com/rangermix/TwitchDropsMiner/pull/164) · [#167](https://github.com/rangermix/TwitchDropsMiner/pull/167) · [#169](https://github.com/rangermix/TwitchDropsMiner/pull/169) · [#203](https://github.com/rangermix/TwitchDropsMiner/pull/203) · [#211](https://github.com/rangermix/TwitchDropsMiner/pull/211) · [#228](https://github.com/rangermix/TwitchDropsMiner/pull/228) · [#239](https://github.com/rangermix/TwitchDropsMiner/pull/239) · [#258](https://github.com/rangermix/TwitchDropsMiner/pull/258) · [#272](https://github.com/rangermix/TwitchDropsMiner/pull/272) · [#273](https://github.com/rangermix/TwitchDropsMiner/pull/273) · [#274](https://github.com/rangermix/TwitchDropsMiner/pull/274) · [#275](https://github.com/rangermix/TwitchDropsMiner/pull/275) · [#283](https://github.com/rangermix/TwitchDropsMiner/pull/283) · [#284](https://github.com/rangermix/TwitchDropsMiner/pull/284) · [#299](https://github.com/rangermix/TwitchDropsMiner/pull/299) · [#301](https://github.com/rangermix/TwitchDropsMiner/pull/301) · [#298](https://github.com/rangermix/TwitchDropsMiner/pull/298) · [#300](https://github.com/rangermix/TwitchDropsMiner/pull/300) · [#302](https://github.com/rangermix/TwitchDropsMiner/pull/302) · [#303](https://github.com/rangermix/TwitchDropsMiner/pull/303) · [#318](https://github.com/rangermix/TwitchDropsMiner/pull/318) · [#320](https://github.com/rangermix/TwitchDropsMiner/pull/320) · [#321](https://github.com/rangermix/TwitchDropsMiner/pull/321) · [#323](https://github.com/rangermix/TwitchDropsMiner/pull/323) · [#324](https://github.com/rangermix/TwitchDropsMiner/pull/324) · [#325](https://github.com/rangermix/TwitchDropsMiner/pull/325) · [#326](https://github.com/rangermix/TwitchDropsMiner/pull/326) · [#327](https://github.com/rangermix/TwitchDropsMiner/pull/327) · [#328](https://github.com/rangermix/TwitchDropsMiner/pull/328) · [#329](https://github.com/rangermix/TwitchDropsMiner/pull/329) |
| [@Rotograph](https://github.com/Rotograph) | [#234](https://github.com/rangermix/TwitchDropsMiner/pull/234) · [#243](https://github.com/rangermix/TwitchDropsMiner/pull/243) · [#242](https://github.com/rangermix/TwitchDropsMiner/pull/242) · [#260](https://github.com/rangermix/TwitchDropsMiner/pull/260) · [#265](https://github.com/rangermix/TwitchDropsMiner/pull/265) · [#287](https://github.com/rangermix/TwitchDropsMiner/pull/287) · [#309](https://github.com/rangermix/TwitchDropsMiner/pull/309) · [#304](https://github.com/rangermix/TwitchDropsMiner/pull/304) · [#313](https://github.com/rangermix/TwitchDropsMiner/pull/313) · [#305](https://github.com/rangermix/TwitchDropsMiner/pull/305) · [#314](https://github.com/rangermix/TwitchDropsMiner/pull/314) · [#310](https://github.com/rangermix/TwitchDropsMiner/pull/310) · [#286](https://github.com/rangermix/TwitchDropsMiner/pull/286) · [#297](https://github.com/rangermix/TwitchDropsMiner/pull/297) · [#296](https://github.com/rangermix/TwitchDropsMiner/pull/296) · [#319](https://github.com/rangermix/TwitchDropsMiner/pull/319) · [#322](https://github.com/rangermix/TwitchDropsMiner/pull/322) |
| [@Sean-Destefano](https://github.com/Sean-Destefano) | [#49](https://github.com/rangermix/TwitchDropsMiner/pull/49) |
| [@ShimadaNanaki](https://github.com/ShimadaNanaki) | [#279](https://github.com/rangermix/TwitchDropsMiner/pull/279) |
| [@SimpliAj](https://github.com/SimpliAj) | [#72](https://github.com/rangermix/TwitchDropsMiner/pull/72) |
| [@Stein-N](https://github.com/Stein-N) | [#71](https://github.com/rangermix/TwitchDropsMiner/pull/71) |
| [@vurmil](https://github.com/vurmil) | [#12](https://github.com/rangermix/TwitchDropsMiner/pull/12) · [#17](https://github.com/rangermix/TwitchDropsMiner/pull/17) · [#18](https://github.com/rangermix/TwitchDropsMiner/pull/18) · [#100](https://github.com/rangermix/TwitchDropsMiner/pull/100) · [#150](https://github.com/rangermix/TwitchDropsMiner/pull/150) · [#102](https://github.com/rangermix/TwitchDropsMiner/pull/102) · [#101](https://github.com/rangermix/TwitchDropsMiner/pull/101) |
<!-- contributors:end -->

</details>

**Settings → Mining → Reward types** chooses which reward types to mine and, optionally, drag
them into a preferred order; earlier reward deadlines break ties. Position fields also
support keyboard editing; Tab moves normally while changes save, and settings updates
keep your chosen reward or game control focused.
You can also mine chat badges, emotes and other rewards outside your Mining list
while keeping game rewards limited to selected games. See [Reward types](docs/usage.md#reward-types).

The sign-in page also offers an advanced existing-session token option. See the
[authentication guide](docs/authentication.md) for clipboard controls and recovery.
