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
| History | Locally recorded claims, statistics, and CSV export |
| Settings | **General** (theme, connection, proxy), **Mining** (reward types, mining hours, auto-claim, account-link override, ignored names, idle watching), **Games** (priorities and reload), **Notifications** (Discord, Telegram), and **Account & Maintenance** (dashboard password, cache, diagnostics, Twitch logout) |
| Help | A quick explanation of mining and Telegram setup |

Use Left/Right arrows, Home or End to switch Settings sub-tabs from the tab bar.
If your saved language is unavailable after an update, TDM starts in English.

## Show mining progress on another dashboard

`GET /api/status` returns the miner's status as JSON for dashboard widgets and scripts.
Images built from the latest source include `current_drop` for the watched channel.
This field is `null` when mining is paused, outside mining hours, or when the channel
cannot earn the displayed drop. After a channel switch, claim, stream restart or
inventory refresh, it can stay `null` until the next progress update, usually about
a minute. A response during mining includes the following data.

```json
{
  "current_drop": {
    "drop_id": "…", "drop_name": "Drop 1",
    "campaign_id": "…", "campaign_name": "Winter Drops",
    "game_name": "Example Game", "channel": "ExampleStreamer",
    "current_minutes": 120, "required_minutes": 240,
    "progress": 0.5, "remaining_seconds": 7200
  }
}
```

`progress` runs from 0 to 1. The minutes are the ones TDM displays, which can include
estimated minutes that Twitch has not confirmed yet. `remaining_seconds` is the value of the
last progress update, not a running countdown. Reading the status does not need the
`X-TDM-Request` header. With [password protection](dashboard-access.md) it needs a
dashboard session, and the address the widget uses must be an
[allowed host name](dashboard-access.md#allowed-host-names).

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
Leave it enabled to mine games in **Mining list** and any
[reward types you explicitly allow outside the list](#reward-types). Disable it to prefer
those games, then mine other eligible games whenever no selected game can currently
be progressed. Other games stay out of your saved list, so you can keep a short list
of favorites. With an empty list, disabling this option allows all eligible games.
Fallback games with campaigns ending soonest are preferred. Account linking, reward
types, ignored names, mining hours and other eligibility rules still apply. Manual
channel selection retains its existing behavior.

To mine everything except a few games, turn **Priority list only** off and enter those
games under **Settings → Games → Excluded games**, one full name per line. Matching
ignores case, and the list is empty by default. Changes save when you leave the box.
If saving fails, TDM restores the last saved list unless you have started another edit.

Games in your Mining list still take priority, even if you also exclude them.
Other excluded games stay out of automatic selection. You can
[watch an excluded game once](#channels-and-manual-selection) in a source build.

## Reward types

**Settings → Mining → Reward types** lists the four reward types. Untick a type to stop mining
it. These mining choices are separate from the Inventory tab's display filters.

With **Priority list only** on, use **Rewards outside the Mining list** to include
chat badges, chat emotes or other rewards from unlisted games. Each option starts
off. Enable the corresponding type above it first. Listed games come first, even
if you rank badges highest. **Excluded games** and normal account-link rules still
apply. Turning **Priority list only** off restores ordinary fallback for all enabled
types and keeps your choices for the next time you turn it on.

For example, select **Chat badge** to earn badges without adding every game to
your list. TDM will watch a prerequisite needed for a badge and stop targeting that
game when no selected reward remains. Twitch may also credit a game item during
the same watch or include one in the same drop. Your claim settings still apply.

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

In source builds, select the channel name in **Now Watching** to open Twitch in a
new tab. Watching with the same account while TDM runs can disrupt drop progress.
**Show thumbnail** remains off until you turn it on.

You can select an eligible channel from the Main tab. Switching to a different game
while already watching enters **Manual Mode**, which keeps that game as the target.
If the channel becomes unavailable, TDM tries another eligible channel for that game.
Use **Return to Auto Mode** to resume normal game priorities. Manual mode also ends
when its game has no remaining eligible drops or no suitable channel is available.

In source builds, with **Priority list only** off, **Main → Channels → Watch an
excluded game once** lists excluded games with an eligible reward available now.
Choose a game to look up channels, then choose a channel and select **Watch**.
This also works when the automatic queue is empty. Neither saved list changes.
If you exclude a game while watching a channel you picked, that pick continues.
Only that channel is allowed for this game. Returning to Auto Mode, pausing,
reaching the end of mining hours or losing eligibility ends the exception.
TDM won't switch to another channel for the excluded game.

### Channel preferences

In **Settings → Mining**, leave both lists empty to keep the default selection.
Each list saves separately when you leave the field.

- **Preferred channels** accepts up to 20 Twitch login names, one per line. Enter
  the name from the channel URL without the URL or an @ sign. Put your first choice
  at the top. TDM also checks listed channels outside the top directory results
  for a live stream with Drops enabled in a wanted game.
- **Preferred languages or tags** accepts one language code or custom Twitch tag
  per line. For example, enter `it`, `Italiano` and `MMORPG` on separate lines.
  A single exact match is enough. Case and line order do not matter here.

These choices apply only to automatic selection among channels with the same
mining priority, campaign access and earnable drops. TDM tries ranked channels
first, then language or tag matches, then your followed-channel and viewer
preferences. A missing match or unavailable stream metadata never excludes a
channel. Your manual channel selection takes precedence.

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

### Watch your own channels while idle

In builds from the latest source, **Settings → Mining → Idle watching** lets you list
up to 20 Twitch channel names, one per line, highest priority first. An empty list
turns idle watching off by default. Changes save when you leave the box.

TDM tries one listed channel at a time when no wanted campaign is active or none of
its channels is available. It checks the list every two minutes and tries the first
live channel. **Idle watching** appears after a successful stream check.
As soon as TDM selects a channel for a drop, idle watching stops. It also stops during a
pause and outside your mining hours.

Twitch decides whether to count you as a viewer or credit watch time. You may earn
drops even for games you excluded. TDM applies your automatic claiming settings to
those drops. It skips channels with a confirmed ban on your account. Idle watching
alone does not claim channel points bonuses, write in chat or place predictions.

A listed channel gets no priority for drops. If it starts a stream with a drop you want,
TDM finds that the same way as for any other channel. A channel that is live but cannot
be watched, for example a subscriber-only stream, is skipped for up to 15 minutes.

### Join chat while idle watching

This option requires a build from source until the next release. Set up **Idle
watching**, then open **Settings → Mining → Advanced** and turn on **Join chat
while idle watching**. Advanced starts collapsed. Joining chat is off by default.

TDM opens one extra connection to Twitch chat for the current idle channel.
Your name may appear in the chat list. TDM receives and discards incoming messages.
It never writes in chat or shares watch streaks. Twitch decides whether to list
you, and a failed chat login does not stop watching.

TDM leaves when you switch channels, pause, leave mining hours, sign out or
start watching for drops. Turn the option off to leave chat and keep idle watching.
The setting stays saved if you change accounts.

### Join raids while idle watching

In builds from source, set up **Idle watching**, then open **Settings → Mining →
Advanced** and enable **Join raids while idle watching**. This is off by default.
When the current idle streamer starts a raid, TDM joins it with your account.
Others may see you participate. TDM does not follow the destination channel,
switch to it or send a chat message. Chat presence is a separate option.

TDM stops listening when idle watching ends or you turn this off. Drops always
get the available connection slots first. A raid can be missed if there is no
free slot, the connection changes or fails, or Twitch declines the request.

The setting stays saved across sign-ins. Keep `data/idle-actions.sqlite3` with
your other data. It records a fingerprint of each attempt for that account.
TDM skips the action if it cannot save the record. It never retries the same
raid after a lost reply, even after restarting.

### Automatic channel point predictions

With a build from source, set up **Idle watching** and open **Settings → Mining →
Advanced**. **Predict automatically on this account** starts off. Predictions may be
public. **You can lose the points you spend.** The limits apply to each prediction,
so the total spent over several predictions can exceed your limit.

1. Choose **Most voters** or **Most points**. TDM picks the outcome with the most
   participants or the most points, respectively. It skips ties.
2. Set a whole percentage of the balance and a limit per prediction. For
   example, with a balance of 2,500 points, 5% would be 125 points. A limit of
   100 points reduces that prediction to 100 points.
   TDM rounds down and skips stakes below 10 points.
3. Turn the option on to save these choices for the current Twitch account.
   Turn it off before changing the limits or strategy. A different account needs
   its own opt-in. A restart with the same account keeps the setting.

TDM only considers new predictions on the channel it is watching while idle.
About six seconds before voting closes, it checks the current point balance.
It skips predictions if the connection was interrupted, information is missing,
Twitch reports that you already participated, or there is no room for both
subscriptions. Avoid making predictions manually at the same time as TDM.
An outside action can happen before Twitch reports it.

Switching channels, pausing, leaving mining hours, signing out, disabling the
setting or resuming Drops stops pending predictions. TDM cannot undo an action
already sent. It records attempts in `idle-actions.sqlite3` in your data folder
before sending. Keep this file across restarts. If a reply is lost, TDM skips
that prediction instead of trying again. Check Twitch for the actual result.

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

In source builds, select **Group by game** beside the layout buttons to combine a
game's matching campaigns into one card. This setting is off by default. Inventory
remembers your choice. Games stay in the order of their first matching campaign.
A single matching campaign keeps its usual card.

The group shows campaign counts by status and the earliest end time for an active
campaign. **Not Linked (2/5)** means two of the five campaigns with known link
status still need an account link. Open rewards without link information count
toward the group total only. **Link account** opens the first available link for
an unlinked campaign.
Expand the group to see each campaign's rewards and actions. Use **Active** and
**Not Linked** together to find running campaigns that need an account link.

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

## Ignore a single campaign

In source builds, choose **Ignore campaign** under the dates of an active or
upcoming campaign in **Inventory**. If you group by game, expand the game first.
TDM stops targeting the campaign and keeps mining other campaigns for that game.
Use **Mine this campaign** on the same card to undo your choice. The card stays
visible with **Finished** off. Other filters still apply.

Your claim settings still apply to earned rewards. For manual claims, expand the
campaign and choose **Ready to claim on Twitch**. Choices update even while mining is
paused. TDM keeps the 500 most recently ignored campaigns in `settings.json`.
Ignoring another campaign at the limit removes the oldest choice.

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
original in place and disables history writes until restart. Alerts for Open
Reward Campaign rewards earned during that period can be skipped. A failed **Clear** keeps the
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
