# Using the dashboard

After TDM restores your session or accepts a [browser login](authentication.md), wait
for it to discover campaigns. Choose the games and rewards you want, then leave the
miner running while it selects eligible channels and tracks progress.

Link the correct game account to receive in-game rewards. TDM skips campaigns
reported as Not Linked by default, except for Twitch badge/emote campaigns. Check the campaign
on [Twitch Drops](https://www.twitch.tv/drops/campaigns) for eligibility and linking
instructions. Avoid watching Twitch manually with the same account while TDM runs;
simultaneous viewing can disrupt progress.

## Find your way around

| Tab | Purpose |
| --- | --- |
| Main | Login status, the current campaign and drop, wanted rewards, console output, and channels |
| Inventory | Campaigns and rewards, with status, benefit, and game filters |
| History | Two views: **Drop History** (locally recorded claims, statistics, and CSV export) and **Channel points** (the balance history and bets per channel) |
| Points | Channel points of idle watching: pause button, listed channels with balance and last gain (the channel being watched is highlighted), and the channel points log, with shortcuts to the points settings and the points history |
| Settings | Grouped into sub-tabs: **General** (theme, connection, proxy), **Mining** (reward types, mining hours, auto-claim, account-link override, ignored names), **Games** (priorities and reload), **Points** (idle watching channels and the channel points settings), **Notifications** (Discord, Telegram), and **Account & Maintenance** (dashboard password, cache, diagnostics, Twitch logout) |
| Help | A quick explanation of mining and Telegram setup |

Use Left/Right arrows, Home or End to switch Settings sub-tabs, or the History views, from the tab bar.
If your saved language is unavailable after an update, TDM starts in English.

## Connection and refresh settings

In **Settings → General**, **Connection Quality** accepts whole numbers from 1 to 6
and **Minimum Refresh Interval** accepts 1 to 1440 minutes. The dashboard adjusts
numeric entries to whole numbers within those limits before saving. The API rejects
invalid values. On startup, TDM clamps out-of-range integers in `settings.json` and
uses the defaults of 1 and 30 minutes for values of the wrong type.

The new refresh interval applies when the next inventory refresh starts its timer.
Use **Reload Campaigns** to start a new refresh cycle.

Between inventory reads, TDM recalculates the game list when a known campaign or
drop enters the one-hour lookahead, starts, or ends. This can trigger channel
searches and normal auto-claim checks without resetting the refresh timer.
New campaigns missing from the last inventory still need a refresh.

## Choose games and priorities

In **Settings → Games → Mining list**, put the games you most want first. Drag a game to
reorder it, or enter a whole-number priority. **1** is highest. Numbers beyond the
list's bounds move the game to the nearest end; blank or fractional values leave its
position unchanged.

Search for a game and press **Enter** or select **Add Game**. An exact name or a
unique fragment selects the matching game. If the only match extends your title
after a space, colon or dash, choose the typed name or the longer one. For example,
you can add **Path of Exile** even if only **Path of Exile 2** is available.
If several names match, use a more specific search. You can also confirm adding
a manually entered name. Select **Reload Campaigns**
beside **Add Game** after adding games to refresh the miner's selection.

**Select All** keeps your existing priority order and manual entries, then adds missing
games. **Deselect All** asks for confirmation. You can cancel a confirmation with
**Escape**. Your choices are saved for future runs.

Each game shows a **LINKED** or **NOT LINKED** badge, based on the campaigns in your
inventory. Linking belongs to the game account, so a game counts as linked when any of
its campaigns is. Games without a known campaign, such as manually added names, show
no badge. **Available Games** lists linked games first, and your selected games stay in
priority order. The dropdown next to the search filters the available games by link
status; **Not Linked** only shows games known to be unlinked, so games without a badge
are hidden by both **Linked** and **Not Linked**. **Select Linked** adds every linked
game that is not yet selected, keeping your existing order.

Version 2.3.0 adds **Priority list only**, enabled by default; it now sits in
**Settings → Games** above the game list.
Leave it enabled to mine only games in **Mining list**. Disable it to prefer
those games, then mine other eligible games whenever no selected game can currently
be progressed. Other games stay out of your saved list, so you can keep a short list
of favorites. With an empty list, disabling this option allows all eligible games.
Fallback games with campaigns ending soonest are preferred. Account linking, reward
types, ignored names, mining hours and other eligibility rules still apply. Manual
channel selection retains its existing behavior.

## Reward types

**Settings → Mining → Reward types** lists the four reward types. Untick a type to stop mining
it. These mining choices are separate from the Inventory tab's display filters.

Ordering is optional and disabled by default. Enable **Prefer reward types in this
order**, then drag the rows or enter a position number, as in the Mining list. Changes
save immediately. Higher rows come first among currently earnable rewards. Within
the same type, earlier reward deadlines come first, followed by the existing game order.
When only an automatic claim stands between you and the next reward, TDM uses that
reward's type and deadline to rank the campaign. The individual reward in the queue
receives its type rank once the prerequisites are complete.
Selected games always take precedence over additional fallback games. The queue uses
the same order while keeping upcoming and sequential rewards visible. This does not
reorder your saved game list.

An unticked type stays in the list, marked as not mined. Ordering does not re-enable
a disabled type or bypass account linking, campaign times, prerequisites, ignored
rewards or participating-channel requirements. Twitch may progress multiple rewards
simultaneously; this setting selects the preferred channel and campaign.

- **Game reward:** game or publisher rewards (Twitch calls these `DIRECT_ENTITLEMENT`).
- **Chat badge:** badges for Twitch chat.
- **Chat emote:** emotes for Twitch chat.
- **Other reward:** a type reported by Twitch that this version does not recognize.

## Channels and manual selection

TDM chooses among live channels that can earn your selected rewards. Game priorities,
campaign participation, and channel eligibility all affect the choice.

You can select an eligible channel from the Main tab. Switching to a different game
while already watching enters **Manual Mode**, which keeps that game as the target.
If the channel becomes unavailable, TDM tries another eligible channel for that game.
Use **Return to Auto Mode** to resume normal game priorities. Manual mode also ends
when its game has no remaining eligible drops or no suitable channel is available.

### Prefer channels you follow

**Settings → Mining → Prefer channels I follow** is available in v2.6.0 and later
and is off by default. When on, TDM looks up live channels your Twitch account
follows, including channels outside each game's top directory results, and
verifies their drop eligibility with Twitch. The
preference breaks ties between channels with the same mining priority, campaign
allowlist priority, and currently eligible drops. Your Mining list, temporary
queue order and reward settings still take precedence. A manually chosen channel
is protected from the follow tie-break while it stays selected. TDM checks up to
100 live followed channels each time it reloads channels.

### Prefer small streamers

**Settings → Mining → Prefer small streamers** is available from v2.9.0 and is off
by default. Normally TDM watches the live channel with the most viewers among
channels of equal priority. When on, it picks the one with the fewest viewers among
the channels it found (up to 20 per Twitch directory lookup, plus campaign
allowlists) instead. Priorities, campaign allowlists, followed channels and a manually
chosen channel still take precedence; offline channels are never preferred. The
setting applies when TDM next ranks tracked channels for an automatic pick.
Viewer counts alone do not interrupt the current stream.

### Special Events and IRL campaigns

Include the campaign's category in **Mining list**. These campaigns can progress
on their listed participating channels even when a channel streams another category
or lacks the drops-enabled flag. Channels must still be live and eligible. A campaign
without an enabled participating-channel list requires the usual matching category.

Participants streaming categories outside Mining list have the lowest automatic
priority within their mining group. When fallback is enabled, eligible selected
campaigns still take precedence over games outside your saved list. If the watched
participant goes offline or becomes ineligible, another
eligible participant can take over.

## Inventory and the wanted queue

Select a campaign's overview or arrow to expand its rewards and progress. The arrow
supports Enter and Space. Campaign names link directly to Twitch; long game and campaign
names are shortened, with the full name shown on hover. The card and list buttons beside
**Clear Filters** switch the Inventory layout and remember your choice. List view offers
compact rows with artwork, names and dates. Opening a card does not move cards between
columns. In card mode the arrow sits below the linkage badge, with account/mining
actions beside the dates; open campaigns stay open while progress updates arrive. Each
column stacks its own cards, so opening a card only moves the cards below it. On
phone-width screens game and campaign names can use two lines.

For linked games not already selected, **Add to mining list** appends the game at
the end of your saved priority list. With **Allow mining campaigns reported as Not
Linked** enabled, unlinked cards offer the same action while keeping their **Not Linked**
badge, filter status, and **Link account** shortcut. Existing priorities and manual entries
keep their order. The button disappears after the settings save succeeds; a failed save
shows an error and leaves the list unchanged. Adding a game does not change its reported
link status or guarantee progress. Use **Settings → Games** to reorder or remove selected games.

Inventory's **Active**, **Upcoming**, and **Expired** filters include campaigns with
any selected status. **Account link → All / Linked / Not Linked** narrows those
results using Twitch-reported link status. All adds no link restriction; Linked and
Not Linked select their respective states. This display filter does not change mining
eligibility or the account-link override. Fully claimed campaigns stay hidden until **Finished** is selected.
Use the benefit filters and game search to narrow the display further.

Zero-minute subscription rewards are omitted from Inventory and the Wanted Drops
Queue because they cannot be earned by watching. The queue also omits individually
expired rewards and rewards the miner cannot target. Upcoming and sequential rewards
can remain visible, so a queued reward is not necessarily earnable immediately.
Successful claims refresh the queue. In v2.5.0, each queued reward shows available artwork
and the same progress as Inventory; a reward named like its drop is listed once.

### Change the queue order temporarily

On **Main**, drag a game card in the Wanted Drops Queue to mine it sooner. On a touch
screen, press and hold a card first, then drag it. This order takes precedence over
the Mining list, reward-type order and fallback rules, but it only reorders games that
are already queued. Games that join the queue later are placed after the games you
ordered.

The order is temporary: restarting the miner, selecting **Reset to Mining list
order**, or changing **Mining list** (in Settings or with **Add to mining list** in
Inventory) returns to the saved order. To change the default order permanently, use
**Settings → Games → Mining list**.

Starting in v2.6.0, select **ⓘ** next to the queue title to see which rules currently
set its order. Games outside the temporary order use the default rules.

## Account-link override

In **Settings → Mining**, **Allow mining campaigns reported as Not Linked** is off by default.
Enable it to attempt mining when Twitch reports a campaign as unlinked. Disabling
it restores the default account-link requirement. Changes are saved and refresh
game selection. The override leaves Twitch-reported link badges and Inventory
filters unchanged; all other campaign, drop, channel, priority, and ignore rules
still apply.

This option does not connect accounts or guarantee Twitch progress, claims, or
in-game rewards. TDM can display estimated minutes even without confirmed Twitch
progress. Check your [Twitch Drops inventory](https://www.twitch.tv/drops/inventory)
and link the correct game account to receive rewards. Do not unlink accounts just
to troubleshoot a reported status disagreement.

TDM waits for Twitch to report the campaign as linked before automatically claiming
completed game rewards. The mining override applies only to watching. Completed rewards
waiting for a link stay visible in Inventory and leave the Wanted Drops Queue. TDM can
claim them after an inventory refresh reports the link, up to 24 hours after the
campaign ends. Drops containing only Twitch badges or emotes can be claimed without
linking.

## Choose when to claim drops

If Twitch reports full watch time but the ready-to-claim event is missing,
TDM checks inventory again after one minute. If an automatic claim would unlock the
next drop, TDM keeps the campaign eligible while waiting for the event and while
Twitch processes the claim. If [reward ordering](#reward-types) is enabled, TDM uses
the next drop's type and deadline to rank the campaign. A time estimate does not
trigger a claim. The reward still needs a claim ID from Twitch and any required account
link. A stale inventory refresh does not repeat a confirmed regular claim during
the same session.

If a claim fails after a ready-to-claim event, TDM reloads inventory and tries again.
If Twitch refuses the claim after that refresh, TDM stops watching for that drop and
any rewards that depend on it. Manual Mode can end if the game has no other eligible
rewards. TDM can retry after a later inventory refresh or a change to mining settings
if the drop is still eligible. If Twitch sends no usable claim result, TDM checks
inventory before trying again.

TDM claims eligible drops automatically by default. Since v2.8.0, you can change this:

- **Settings → Mining → Automatically claim rewards** sets the global default.
- Expand a campaign in **Inventory** and set **Game claim mode** for all of its
  game's campaigns or **Campaign claim mode** for just that campaign.

A campaign override takes precedence over its game's setting. A game override
takes precedence over the global setting. Select **Inherit** to clear an override.

With **Claim manually**, TDM can still earn watch progress. Use **Ready to claim on
Twitch** or open the [Twitch Drops Inventory](https://www.twitch.tv/drops/inventory)
and claim the drop while Twitch still offers it. Manual mode leaves the claim to you,
including near expiry. A later drop that requires this reward can progress after
Twitch reports the claim. Other eligible drops can continue. Re-enabling auto-claim
lets TDM claim still-eligible drops when it checks inventory again.

Twitch can grant some rewards directly when you reach the watch goal. The auto-claim
setting controls claim requests sent by TDM.

## Ignore unwanted reward names

In **Settings → Mining → Ignored Drop Keywords**, enter one literal part of a drop name per
line. Matching ignores case; these are plain substrings, not regular expressions.
Blank lines and surrounding whitespace are removed, and duplicate entries are combined.
The list is empty by default.

A matching unclaimed reward and unclaimed rewards that depend on it are ignored.
Prerequisite-only branches with no remaining wanted reward are skipped, but a
prerequisite shared by an allowed reward can still be mined. The dashboard distinguishes
ignored and skipped rewards from claimed rewards.

These rules control what TDM intentionally targets. Twitch may still award simultaneous
progress to an ignored reward while another reward advances.

## Drop history

The **History** tab records successful claims made by the miner in
`data/drop_history.json`. Claims that were already completed on Twitch are not backfilled.
If Twitch omits a drop title or a reward name, History keeps the claim and any
available names. TDM also reads older histories with these missing names and saves
the correction with the next new claim.

Filter by game name or a **claimed on or after** date, browse the pages, and view
per-game and per-month statistics. The date filter begins at midnight UTC on the
selected day; displayed claim times use your browser's local timezone.

**Export CSV** downloads the current filtered view. The file supports Unicode game
names and includes a UTF-8 byte-order mark for spreadsheet compatibility.
**Clear** deletes all entries in the current history, including records hidden by a
filter. Twitch rewards and local recovery backups remain available.

On startup, TDM moves an invalid or unsupported history file to
`data/drop_history.json.bad` or the next numbered backup and starts an empty history.
Keep the backup for recovery. If TDM cannot read or move the file, it leaves the
original in place and disables history writes until restart. Alerts for sitewide
rewards earned during that period can be skipped. A failed **Clear** keeps the
current history available.

## Refreshing and clearing cache

Use **Reload Campaigns** (in the Inventory filter bar or beside the Mining list's **Add
Game** button) after changing the games you want or when you need to refresh campaign
selection. **Settings → Account & Maintenance → Clear All Cache** discards derived
campaign and channel data,
then reloads it from Twitch. It preserves Twitch login, settings, and dashboard
password protection.

Clearing cache is useful for recovery; it cannot correct inaccurate campaign details
returned by Twitch. If progress or eligibility still looks wrong, follow
[Troubleshooting](troubleshooting.md).

[All guides](README.md) · [Telegram and Discord notifications](notifications.md)

## Mining hours

Version 2.3.0 adds **Settings → Mining → Mining Hours**. **All day (24/7)** is the default.
Choose **Custom time range** and enter start and end times to watch only during that
window each day. The start is included and the end is excluded. A range such as
22:00–06:00 crosses midnight; equal start and end times mean all day.

Times use the local timezone of the device running TDM, not the dashboard browser.
For Docker, configure `TZ` to your home internet connection’s timezone, as described
in the [installation guide](installation.md). Clock or daylight-saving changes are
rechecked at least once per minute; normal start/end boundaries are scheduled directly.

Outside the window, the status shows **Outside mining hours** and watching stops.
The miner stays signed in. Reloads, cache clearing, and mining-policy recalculations
wait until the next window, when TDM fetches fresh inventory and resumes selection.
Changing the hours takes effect immediately after a successful save. Blank or invalid
times are rejected; save failures keep the previous schedule and show an error.
Malformed saved schedules are rejected at startup rather than silently mining all day.

This setting pauses watching, not Twitch reward claims: already earned rewards can
still be claimed through existing notifications or work already underway. It does
not guarantee Twitch-side progress. Reload the dashboard after upgrading to load the
versioned frontend controls.

## Idle watching

**Settings → Points → Idle watching channels** lists Twitch channels (lowercase
logins, at most 20) that TDM watches when nothing can be mined. With one slot (the
default), idle watching runs only when no drop can be mined and only inside mining hours.
A listed channel that a drop can use goes to drop mining instead.

**Channels watched at a time** (`watch_slots`, 1 or 2, under **Settings → Points**): with 2,
idle watching also runs while a drop is mined. TDM then watches one listed channel next
to the drop channel, on a second watch of its own. It uses only listed channels that
drops cannot use and whose current stream lists no drops campaign for a game TDM mines
with a drop still to earn. A campaign for another game, a finished campaign, or a
Twitch-wide drop such as Twitch Recap (not in the inventory, or in a special category) does not count
(TDM asks Twitch when the stream starts and again every 15 minutes, so a campaign
that starts mid-stream can go unnoticed for up to 15 minutes, or longer while the repeat
check keeps failing, because the last answer is kept; while the first check has
no answer, or failed, the channel is not used, and a failed check is retried after 2
minutes). Drop mining keeps its channel, and the second watch is designed
not to take drop progress (the drops checks above); a live run has not confirmed that yet. While drop
mining reloads its channel list (hourly), the second watch pauses and continues after
it; with 2 slots TDM tracks fewer drop channels, so the listed channels and their
events still fit. The **Points** tab marks that channel
**Watching (second slot)**; the channel list and the status line keep showing drop
mining. Visits, priority, claims, shares, raids, moments, predictions and chat work on
it as below. When nothing can be mined, idle watching runs as with one slot. Two watches
double the video traffic. This mode has run against Twitch in one case only: whether
Twitch credits points and drops for two watches at a time is unknown.

While the second slot watches nothing, the status line of the **Points** tab reads
**Active, but the second slot watches nothing** and counts the listed channels per reason:
outside mining hours, offline, banned, watched for drops, usable by drops,
with a campaign for a game TDM mines, drops check failed, not checked yet, and visited or
at their points limit. When no listed channel is live it says so instead. The channel points log gets
one line when that picture changes ("Second slot watches nothing: 3 listed channels (...)"),
one line when the second watch of a channel ends, with its reason, and one when it watches
that channel again. At debug level the server log names the drops campaigns a stream lists, and
the reason per channel when it changes, so a stream that keeps the slot empty can be found.

- Each live listed channel gets one visit of up to 7 minutes per stream, to count toward
  its watch streak. Finished visits are kept in `data/idle_visits.json` together with
  the account they belong to, so a restart or a new login with the same account does not
  repeat them. Switching to another account drops the previous account's visits and
  shares, so switching back can repeat visits and resend a share whose outcome was
  unknown. If the file is damaged, TDM leaves it as it is and neither saves visits nor
  shares watch streaks until the file is fixed or deleted and TDM restarts.
- Twitch counts a stream that starts less than 30 minutes after the channel's last
  stream ended as the same stream. When such a restart follows a visit that got its
  watch streak bonus, TDM skips the visit. Otherwise the restart gets a visit, also
  when TDM did not see the channel go offline. TDM remembers this only while it runs.
- A listed channel where the account is banned is skipped. After a timeout ends, TDM
  tries the channel again without waiting for the next idle start.
- After the visits, TDM watches the first live listed channel in priority order for
  channel points. The `idle_priority` setting picks the order, for the visits and for
  this pick: `list` (default, the order of the list), `points_low` or `points_high`
  (lowest or highest balance first; a channel whose balance TDM has not read yet comes
  last), or `subscribed` (channels with an active points multiplier, such as a
  subscription, first, largest multiplier first). Ties keep the list order. With the
  balance orders TDM keeps watching its channel while it stays live, until another
  live listed channel's balance is more than 1000 points lower (`points_low`) or higher
  (`points_high`); a visit to a new stream still goes first. Between a favorite and a
  channel that is not one, that margin does not apply.
- `idle_streak_first` (on by default) makes the watch streak visits. Turned off, TDM
  makes no visits and watches the first channel in priority order.
- `streak_recovery` (on by default): a visit that ran its full 7 minutes without a watch
  streak bonus gets up to 2 more visits in the same stream, after every other channel's
  first visit and at least 10 minutes apart. A watch streak bonus ends them. TDM cannot
  see whether a streak is at risk, so this is a second try, not a recovery Twitch
  confirms. Twitch's own recovery (5 minutes of a new live stream within 24 hours of the
  missed one) is covered by the visit every new stream gets. TDM remembers recovery
  visits only while it runs.
- Options per channel: the gear button of a row in the idle list opens that channel's own
  options (the `idle_channel_options` setting, keyed by login). A row with any option set
  shows a dot. Removing a channel from the list removes its options. Six options replace a
  global setting for that channel only, each set to Default (the global value, shown in
  the label), On or Off: the points bonus claim (`claim_channel_points`), raids
  (`follow_raids`), moments (`claim_moments`), predictions (`predictions_enabled`),
  watch streak visits (`idle_streak_first`) and chat (`join_chat`). With visits off for a
  channel, it gets no first or recovery visits and no watch streak share (the global
  visits setting does not stop shares, which have their own setting); a recovery
  visit also needs `streak_recovery`. Three more options order and limit the pick after
  the visits: Favorite puts the channel first in the priority order (inside the favorites
  and inside the rest, `idle_priority` still decides), a points limit (1 to 100000000)
  stops TDM from staying on the channel once its last known balance is at or above the
  limit (an unknown balance counts as below), and Streak only gives the channel its visits
  but never stays on it. The visits of such a channel still run. When every live listed
  channel is excluded this way, TDM watches nothing after the visits.
- **Import followed channels** (next to the idle list) appends the channels your account
  follows, oldest follow first, to the end of the list until it holds 20. Channels already
  listed and invalid logins are skipped, the existing list and its order stay. It reads
  at most 20 pages of 100 follows and needs a logged-in account. The line next to the
  button says how many were added, how many were already listed and how many did not fit
  the limit of 20. If Twitch cannot be read, nothing changes. TDM does not log the follow
  list, only these three counts. The request is `POST /api/points/import-follows`. The
  import has not run against live Twitch yet. With 2 channels watched at a time, listed
  channels added while the tracked channel list is full get room at the next channel
  reload (at most an hour).
- A listed channel may stream a game with drops that is not in your Mining list. Twitch
  can then credit progress on those drops while TDM idle watches the channel, and TDM
  claims a finished drop as it does every claimable drop in the inventory.
- **Claim channel points bonus while idle watching** (on by default) claims the channel
  points bonus while idle watching. Twitch creates a bonus only on the channel being
  watched, so on the other live listed channels TDM only claims a bonus that was left
  open, for example while you watched that channel in a browser. TDM never claims on a
  channel that is not listed, is offline, has banned the account or that a drop can
  use, and never while mining drops with one slot, while paused or outside mining hours. A claim
  counts only when Twitch returns it. After a failed claim on the
  watched channel, TDM reads its points again on the next idle steps (about every 30
  seconds) and retries at most twice per watched channel; after that it waits for
  Twitch's next bonus message, the next periodic points read (about every 5 minutes) or
  another channel. A successful claim allows two retries
  again. A failed claim on another listed channel is retried by the next points read.
- About every 5 minutes while idle watching, TDM reads the channel points of the live
  listed channels in one request: balance, active multipliers and an open bonus, which it
  claims. The watched channel is part of it when nothing else read it since the last one,
  so a bonus whose notice got lost (for example during the channel reload) is still
  claimed within about 10 minutes. A failed or partial read waits for the next one.
- When idle watching starts, and after an account change, TDM reads the balance of every
  tracked listed channel that has none yet, offline channels too, in one request. This
  includes channels that drops can use: for those it only reads the balance and never
  claims a bonus. A channel left without an answer is tried again after 5 minutes. The
  read runs only while idle watching runs, so with one slot (see above) the balances wait
  until nothing can be mined. Until a channel is read, the **Points** tab shows its last
  saved balance from the points history, greyed; the saved value is shown only and is not
  used for bets or the priority order.
- **Pause channel points** (the button on the **Points** tab, or `POST /api/points/pause`
  with `{"paused": true}` or `false`) stops idle watching and its watch until resumed or
  until TDM restarts. Drop mining is not affected. The status line of the tab shows
  **Active**, **Paused** or **Inactive** (idle watching is not running). If the request
  fails, the button keeps its state and the tab shows an error.
- The **Points** tab lists the listed channels with their live state, the last known
  balance and the last gain (amount, reason and time); a dash means TDM has not seen a
  balance or a gain yet. Below it, the channel points log keeps its own lines (gains,
  claims, visits, shares, pause), separate from the main console and kept for the
  current run. Like the main console, it drops lines older than 24 hours. The settings of this section are under **Settings → Points** (the Points tab has a shortcut button) and save when changed; a
  failed save shows an error and restores the previous value.
- The **Channel points** view of the **History** tab (a shortcut button on the **Points** tab opens it) shows one listed channel at a time
  or **All channels** together (pick it in the select). For one channel it draws a line
  chart of its balance over time. Below the chart, a table of the points gained by source
  (watching, bonus claim, raid, watch streak, prediction, other) with their total, and the
  bets TDM placed: won, lost, refunded and their net. The prediction row and the net are
  the same number: a win adds its payout less the stake, a loss subtracts the stake, so
  it can be negative. Gains count whenever Twitch reports them for the account, also
  while drop mining runs, outside mining hours or while you watch on another device,
  once TDM has looked the channel up (idle watching does that when it starts). Points
  you spend are not subtracted, and predictions you place yourself are not counted. These counts run since TDM first recorded the channel, the date
  shown above the table; a channel recorded before TDM kept that date shows "Since the
  points history began". **All channels** adds up every channel's counts and draws no
  chart. Under the tables, the bet list shows the bets of the last 90 days, newest first
  and 20 at a time, with the time, the prediction's title and the result with its net.
  Open a row for the picked outcome, the stake, the odds, the payout and the times the bet
  was placed and ended. A bet without a result shows "Pending", and "No result" a day
  after it was placed; "(unconfirmed)" means Twitch did not confirm the bet. The list
  shows the logged-in account's bets on the listed channels only. Balance changes are kept as one sample per 5 minutes for the last 24
  hours, then one per hour; samples older than 30 days are dropped, and a 24 h / 7 d /
  30 d selector sets the period the chart shows. It fills as TDM
  sees balance changes, so a new install starts empty. The data is kept in
  `data/points_history.json`, for one account (logging in as another account starts it
  empty) and bounded: 30 days of balance samples and at most 20 channels, and a
  channel removed from the list is dropped at the next save. If that file cannot be read
  or its overall shape is unexpected, TDM logs one warning, keeps recording in memory for
  the current run and does not overwrite it: fix the file or delete it, then restart. A
  single damaged channel entry is skipped with a warning and left out at the next save. TDM
  saves the history at most every 5 minutes, and also when idle watching stops and when
  it closes.
- **Share watch streaks while idle watching** (off by default) shares a watch streak
  once Twitch marks it shareable, once per milestone, for live listed channels. The
  check runs about every 5 minutes and right after a watch streak message. Twitch posts
  a visible watch streak notice in the streamer's chat under your name, and a share may
  give bonus channel points. Sharing happens only while idle watching, never while
  mining drops with one slot, while paused or outside mining hours.
  - TDM records each share in `data/idle_visits.json` before it sends it (the newest 100
    are kept), so a restart or a new login with the same account does not send it again.
    A share that cannot be recorded is not sent; a later check tries again once the file
    can be written.
  - A share whose outcome is unknown (no reply, a timeout, a server error, or a reply
    without the shared milestone) is not sent again. Only a reply with an error code and
    a null milestone counts as a refusal; a refused share is tried once more, also after
    a restart.
- `claim_moments` (on by default) claims a community moment on a live listed channel
  once per moment. It costs nothing and is not visible to others.
- `follow_raids` (off by default) joins a raid that starts on the idle-watched channel,
  once per raid. Joining is visible to the streamer. TDM does not watch the raid target:
  it keeps watching its listed channels. Twitch may refuse the request with an integrity
  check error; TDM logs the failure and does not retry it.
- `predictions_enabled` (off by default) bets channel points once per prediction on live
  listed channels, by default 6 seconds before the prediction closes, using the vote
  counts seen last. Bets spend points and are visible to the streamer. The timing uses the
  host clock against Twitch's start time, so keep the clock synchronised: a clock that
  is more than a few seconds off bets too early on early counts, or not at all.
  - Once means one bet per prediction. TDM never sends a second bet on a
    prediction, also not after a failed or unanswered bet. It places no bet on a
    prediction that was locked, ended or canceled, or that Twitch reported the account
    already bet on while TDM listened (for example a bet placed in a browser). TDM keeps
    the latter in memory only: after a restart or a new login it can bet again on a
    prediction that is still open, because Twitch reports a bet only at the moment it is
    placed. A bet TDM sent itself is different, see the bet log below.
  - `data/bets.jsonl` is the bet log, one JSON line per step of each bet TDM sends. A bet
    that was withdrawn before it was sent leaves no line. A record
    holds the event id, account, channel, prediction title, picked outcome, stake, odds,
    the time it was placed, whether Twitch confirmed or refused it, and the result
    (won, lost or refunded, the payout, the net and the end time) once Twitch reports it.
    It feeds the bet list of the **History** tab and keeps the result line coming after a
    restart. Records older than 90 days are dropped when the file loads. The line is
    written before the bet is sent, so a restart never bets on the same prediction twice,
    whatever the reply was. If the line cannot be written, TDM places no bet and the
    points log says so. A line that is damaged in the middle of the file is skipped; TDM
    then keeps the original as `bets.jsonl.bad` and rewrites the file from the valid
    lines. A last line cut off by a crash is dropped without a copy. If the file cannot be
    read, or the copy cannot be kept, TDM does not write it and places no bet until that is
    fixed.
  - `prediction_strategy` picks the outcome: `smart` (default) takes the two outcomes
    with the most users and, when their user split is within 20 percentage points, bets
    on the one of the two with fewer points, otherwise on the outcome with the most users; `most_voted` picks the most
    users, `high_odds` the fewest points (the largest payout per point), `favourite` the
    most points placed, `fixed` outcome number `prediction_fixed_option` (1 to 10, default
    1, counted in the order Twitch lists the outcomes; fewer outcomes skip the bet). A tie
    picks the first outcome.
  - `prediction_timing` sets when the bet is placed: `before_close` (default)
    `prediction_delay_seconds` (default 6, 0 to 3600) before the window closes,
    `after_open` that many seconds after the prediction opens, `percent`
    `prediction_timer_percent` (default 50, 1 to 99) percent of the window after it opens.
    No mode bets later than 1 second before the window closes, and a time already past
    means a bet at once. The time is set when TDM first sees the prediction; changing the
    option later does not move a bet that is already waiting.
  - **Settings → Points** shows the outcome number only with the `fixed` strategy, the
    seconds only with `before_close` or `after_open` and the percent only with `percent`.
    A hidden field keeps its saved value.
  - Three filters skip a bet and write a line to the points log. All are off at their
    default. `prediction_min_balance` (0 to 10000000, default 0) skips while the channel
    balance is below it. `prediction_min_voters` (0 to 1000000, default 0) skips unless at
    least that many users voted over all outcomes. `prediction_min_odds` (1 to 100,
    default 1, two decimals) skips unless the chosen outcome pays at least that many
    points per point staked. The odds count TDM's own stake: all points plus the stake,
    divided by the chosen outcome's points plus the stake, because a bet lowers its own
    payout (in a small pool it can halve it). The filters use the vote counts seen last,
    when the bet is due.
  - The stake is `prediction_percent` (default 5) of the channel's balance, rounded
    down, at most `prediction_max_points` (default 1000) and never more than the balance.
    `prediction_max_pool_percent` (0 to 100, default 10) also caps it at that percent of
    the points already on the chosen outcome; a capped stake below 10 points skips the
    bet. Predictions pay out the whole pool to the winners with no house edge, so no
    strategy has a built-in gain, and a bet lowers its own payout: with the outcome
    priced by its share of the points, the expected loss per bet is at most the stake
    times its share of that outcome's pool (less for a favourite). The cap keeps that share small in small
    pools; it does not make betting profitable. With `after_open` timing the pool is
    still small when the bet is due, so the cap skips most bets; 0 turns it off. The
    History tab's Prediction row shows what bets won or lost per channel.
    No bet is placed below 10 points, with an unknown balance, or when the prediction is
    no longer open, or when Twitch sent a prediction without a usable start time or
    length. Each such skip and each result (won, lost, refunded) goes to the channel
    points log; a bet that may not be placed at that moment (paused, option off,
    channel offline or usable for drops) is not logged there. A bet without an answer from Twitch (a timeout, a lost connection, a server
    error such as "service timeout", or a reply without a result) is logged as possibly placed. The result of every
    bet TDM sent is logged when Twitch sends one. No strategy is known to beat the other
    viewers.
- `join_chat` (off by default) joins the chat of the idle-watched channel over Twitch's
  chat websocket with your session, and leaves it when TDM switches channels, stops idle
  watching or pauses channel points. TDM never sends chat messages. Twitch lists no
  channel points for chat, so this only shows you in the chat's viewer list. While
  joined, Twitch sends TDM every chat message of that channel, which TDM reads and
  drops; on a busy channel that is steady network traffic. A lost
  connection is retried with a growing wait of at most 5 minutes; the wait starts over
  only after a connection stayed up for a minute. When Twitch refuses the chat login,
  TDM does not try again until the account or its session token changes, or until
  `join_chat` is turned off and on again.
- The bonus claim, raids, moments, predictions and chat run the same checks again right
  before each request: only while idle watching, only on live listed channels where the
  account is not banned, and never on a channel that drops can use, while channel points
  are paused or outside mining hours. Raids and chat use only the watched channel;
  claims, moments and predictions use every live listed channel. TDM follows the raid,
  moment and prediction events only while idle watching and only for the options that
  are on. A request that had to wait, for example for a login, is checked once more when
  its turn comes. If the action is no longer allowed, or another login started, TDM does
  not send it; a later message about the same raid, moment or prediction can start it again.
- While idle watching, TDM sends a stream lookup for listed channels it does not track
  yet, a channel points read when it starts watching a channel, one batched channel
  points read of the live listed channels about every 5 minutes, and a watch
  streak read about every 5 minutes when sharing is on, and one account login read
  when it first joins a chat. The normal watch loop also sends its drop
  progress request for the watched channel every minute, and each newly tracked idle
  channel gets a ban status check and, when live, a drops check (repeated on each later
  stream check of that channel). A listed channel counts as a drop channel only when that
  check shows a campaign your account can earn. A failed check counts as no drops for a
  new stream and keeps the last result for a running one; TDM checks again on the next
  viewer count update from Twitch, about two minutes later. The
  hourly channel reload usually drops the idle channels (an idle channel streaming a
  wanted game stays tracked), so the stream lookup and the channel points read run
  again after it.
- TDM tracks at most 198 channels, drop and idle channels together, because the channel
  points topic takes one websocket slot, also with an empty idle list. Idle channels
  over that limit are skipped with a warning and retried the next time idle watching
  starts. The raid, moment and prediction events use the room that is left; when it runs
  out, some of them are not followed and the channel points log says so once.

## Pause mining

Select **Pause** in the status bar and choose **For 10 minutes**, **For 1 hour**,
**Until tomorrow**, or **Until I resume**. Watching stops right away and the status
shows **Paused**, or **Paused until** the resume time. A timed pause resumes by itself;
10 minutes and 1 hour use elapsed time, so clock corrections cannot change their length.
**Until tomorrow** ends at the next midnight in the miner's local time, like mining hours.
Select **Resume** to continue early. Resuming fetches fresh inventory, and mining hours
still apply afterwards.

Use it while you watch Twitch with the same account, so the two do not compete.
The pause is not saved: restarting TDM resumes mining. Already-earned rewards can
still be claimed while paused. Automations can call
`POST /api/pause` with `{"paused": true, "duration": "10m"}` (`"1h"`, `"tomorrow"`,
or omit `duration` to pause until resumed) and `{"paused": false}` to resume; the
request needs the `X-TDM-Request: 1` header and, with password protection, a
dashboard session.
