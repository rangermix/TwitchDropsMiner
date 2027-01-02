# Telegram and Discord notifications

TDM can send Telegram and Discord alerts for claimed drops and new versions.
In v2.9.0 and later, it can also warn you about campaigns ending soon and problems
with login or watching.

## Choose what to be notified about

Event choices are available in v2.6.0 and later.

**Settings → Notifications → Notify me about** applies to every configured provider:

- **Claimed drops** is on by default. It covers claims through live events, at startup
  and during inventory checks.
- **New TwitchDropsMiner versions** is off by default. When on, TDM checks the latest
  GitHub release at startup and every six hours. Each configured provider receives
  an alert for the latest version if it is newer than both the installed version
  and the last version that provider accepted. If one provider fails, the next
  check can retry it without repeating the alert on the other provider. TDM
  remembers successful deliveries across restarts. Follow the
  [installation guide](installation.md) to install updates.
- **Wanted campaigns ending within 24 hours with unclaimed drops** is off by default.
  When on, TDM checks after it rebuilds the wanted games list, including after
  an inventory refresh, and sends one alert per
  Twitch account and campaign of a game in your
  mining queue that ends within 24 hours and still has drops TDM would mine. Drop
  counts match the wanted queue, including sequential drops that are still pending.
  Alerted campaigns are remembered in `data/campaign_alerts.json` so a restart does not repeat
  them. A campaign counts as alerted once any configured provider accepts the alert; if
  every provider fails, TDM retries the next time it rebuilds the list.
- **Problems** is off by default. During mining hours (and outside a dashboard
  pause), TDM sends one alert when it has not been
  logged in to Twitch for 30 minutes, or when a channel is selected but no watch request
  has succeeded on it for 15 minutes. It sends one more message when you are logged in
  again or a watch succeeds on the same broadcast. A stall ends quietly when you
  switch channels, go offline, log out or pause mining. A successful watch request
  does not prove that Twitch credited drop progress. A failed problem alert is
  retried every minute while the problem lasts.

Each checkbox saves immediately. A failed save restores the previous choice.

## Set up a bot

1. Open [@BotFather](https://t.me/BotFather) in Telegram and create a bot. Keep the
   bot token private.
2. Start a conversation with your new bot and send it a message.
3. Find your chat ID using the Telegram setup instructions in TDM's **Help** tab.
4. In **Settings → Notifications → Telegram Notifications**, enter the bot token and chat ID.
5. Select **Test Connection**. A successful test sends a message and saves the
   settings. **Save Settings** saves without sending a test message.

If testing or saving fails, the dashboard displays an error. Check the token, chat ID,
whether you have started the conversation, and the miner's access to Telegram before
trying again. Do not post the token or a URL containing it in a support request.

## Update or disable notifications

The token is stored on the miner and is not returned to the browser. Leave the token
field blank to reuse the saved token when testing or changing the chat ID. Enter a
new token when you intend to replace it.

To disable notifications, clear the chat ID and select **Save Settings**. To enable
them again, enter the chat ID and save or test the connection.

## Delivery behavior

Repeated events for an already claimed drop do not send duplicate alerts. Telegram
delivery failures do not undo a successful Twitch claim. Failed claim alerts are
not retried. Check the **History** tab or your Twitch inventory if an alert is
missing; the absence of a Telegram message does not mean a claim failed.

## Discord webhook setup

Sending alerts to an existing thread requires a Docker image built from the latest source.

1. In your Discord server, open the target channel's **Edit Channel → Integrations →
   Webhooks** settings and create a webhook. You need permission to manage webhooks.
2. Copy its URL and enter it in **Settings → Notifications → Discord Notifications**. TDM accepts
   `https://discord.com/api/webhooks/ID/TOKEN` URLs. For a forum or media channel,
   append `?thread_id=THREAD_ID`. Replace `THREAD_ID` with the numeric ID of an
   existing post in that channel. Use only digits, with no leading zeros. TDM does
   not create threads. It rejects other parameters, alternate hosts and redirects.
   Keep the full URL private.
3. Select **Test Connection** to send one test message and save the URL, or **Save
   Settings** to save without sending a message. A failed save remains an error even
   when the test message was delivered.

Leave the URL blank to reuse the saved webhook. The browser receives only a masked
placeholder. **Remove Webhook** deletes the saved URL and disables Discord alerts.
Enter a new URL to enable them again. This does not delete the webhook in Discord.
To change threads, enter the complete URL with the new thread ID. The destination
applies to connection tests and all enabled Discord alerts.
If saving fails, the dashboard keeps the URL in the input so you can retry. After
signing out or reconnecting, paste the URL again before testing a new destination.

Discord alerts cover live-event, startup and inventory claims just like Telegram.
Claim embeds include the first available public Twitch reward image. Bundles still
list every reward name; missing or unsupported artwork falls back to the same text
notification. TDM does not download the image or send private/signed image URLs.
Both providers can be enabled together. Failed claim alerts do not undo Twitch claims
and are not retried. Discord messages cannot ping users or roles. TDM's diagnostics
include only the Discord response status or connection outcome, never the webhook
URL or response body. Do not include the URL in support requests.

[All guides](README.md) · [Using the dashboard](usage.md)
