# A reminder that comes to you

tealeaves can remind you that there are follow-ups to look at. The reminder opens [a page with at most three of them](../using/overview-and-follow-ups.md#deal-with-a-few-at-a-time).
Everything here is off until you set it up.

| | What you do once | What leaves your server |
|---|---|---|
| **[Your calendar](#in-your-calendar)** | Download one entry and add it to your calendar | Nothing |
| **[Your phone](#on-your-phone-or-by-email)** | Enter the address that your notification app gives you, and send a test | "3 things to follow up on", or "2 things are due today", and a link |
| **[Email](#on-your-phone-or-by-email)** | The same, with your mail server | The same |

With nothing to follow up, no message is sent. None ever holds a name or a text.

## In your calendar

Press **in your calendar** under the page with the next follow-ups.
[Overview and follow-ups](../using/overview-and-follow-ups.md#have-your-calendar-remind-you) says what the entry holds. It comes on the days you chose, also when nothing is open.

## On your phone or by email

1. Press **by a message** under the same page, or **Set up a reminder** under Settings, Schedules. Only an admin can see and change it.
2. Enter [the address of a service](#the-address-of-a-service). It is stored encrypted and never shown again.
3. Choose the days and the times, check the address that you open tealeaves with, and tick **Send me a message**.
4. Press **Save**, then **Send a test**. The page says what became of it, mostly within seconds: it was sent, the service didn't answer, or it
    refused it. What the service itself said isn't shown.

- **When it comes:** on the days that you tick, and on the morning of a day on which something is due or that you put something off to. Never more than
    one a day: when both fall on one day, it comes at the earlier time.
- **When the service is down:** it is tried again after 10 minutes and after another hour, then left for that day. Status and Settings say so.
    When the service took the message and then said nothing, it isn't sent again, as it may have arrived.
- **When your server was off:** it still comes up to three hours late, but not after midnight.
- **Another `session.key`:** the address can't be read with it. The page asks you to enter it again.

## The address of a service

The address begins with the service, and most hold a token or a password. It names one place to send to, not several. Services that you can run yourself are marked. Write `https` services with
the `s` at the end, such as `ntfys`; without it the message, and a password in the address, goes unencrypted, which fits only inside your own network.

| Service | You can run it yourself | The address | Where its parts come from |
|---|---|---|---|
| Discord | | `discord://webhook-id/webhook-token` | The webhook that you make in a channel's settings: the last two parts of its address |
| Email | yes | `mailtos://me:password@mail.example.com?from=tea@example.com&to=me@example.com` | Your mail provider. Many want a password made for one app |
| Gotify | yes | `gotifys://gotify.example.com/app-token` | In Gotify, under Apps, make one for tealeaves |
| Home Assistant | yes | `hassios://ha.example.com/access-token/notify.my_phone` | A long-lived access token from your profile, and the name of your phone's notify action |
| Nextcloud Talk | yes | `nctalks://me:app-password@cloud.example.com/room-token` | An app password from your security settings, and the last part of the room's address |
| ntfy | yes | `ntfys://ntfy.example.com/my-topic`, with `me:password@` before the server if it asks for one | The topic that your phone listens to. On a public server, anyone who knows its name can read it, so make it long |
| Pushover | | `pover://user-key@app-token` | Your user key, and the token of an application that you make there |
| Signal | yes | `signals://signal.example.com/+15555550100/+15555550101` | Your own [signal-cli-rest-api](https://github.com/bbernhard/signal-cli-rest-api): the number it sends from, and yours |
| Slack | | `slack://token-a/token-b/token-c/#channel` | An incoming webhook: the last three parts of its address |
| Telegram | | `tgram://bot-token/chat-id` | A bot that you make with BotFather, and the id of your chat with it. Write to the bot first |

These work too: a webhook that takes JSON, Apprise API, Bark, Google Chat, Join, LINE, Mattermost, Microsoft Teams (Workflows), Nextcloud, Prowl, Pushbullet, Rocket.Chat,
Simplepush, Threema Gateway, Webex and Zulip. tealeaves sends through the library [Apprise](https://github.com/caronc/apprise), whose page has the address of each.

- **Signs such as `@`, `/`, `:`, `#`, `?` or `%` in a password** have to be written as in a web address: `%40`, `%2F`, `%3A`, `%23`, `%3F` and `%25`.
- **Only some options** after a `?` are taken: `to`, `from`, `smtp`, `user`, `pass`, `name`, `mode`, `auth`, `token`, `priority`, `tags` and `sound`.
- **Certificates are always checked.** With a certificate that your server doesn't know, such as one that a service at home made for itself, nothing is sent and the
    page says that it was refused.

## What the service sees

How many things there are and whether they are due today, the link with the address of your tealeaves, your server's internet address, and when it was sent. The link holds no key: whoever opens
it has to reach your server, and then to sign in. Some chat services open a link by themselves to show a preview of it. From outside your network they reach nothing,
and on a public address the sign-in page.

**Next:** [Overview and follow-ups](../using/overview-and-follow-ups.md), or see [every outside connection](../reference/privacy.md#every-outside-connection).
