# Twilio Voice Plugin

Real phone calls for Sapphire — she answers your Twilio number(s) and can place
calls out. Works behind NAT with **zero open ports** (outbound SIP registration
holds the pinhole). One live call per number; multiple numbers run concurrently.

> Working notes — short on purpose, will be finalized later.

## Twilio setup (new console — use the search bar at the top for everything)

1. **Buy a number** — Phone Numbers → Buy a number.
2. **Create a SIP domain** — search *"SIP domains"* → create one
   (e.g. `yourname.sip.twilio.com`).
3. **Create a credential list** — search *"Credential lists"* → new list, add a
   credential (username + strong password). This is what Sapphire logs in with.
4. **Wire the domain** — on your SIP domain: attach the credential list under
   **Voice Authentication**, and enable **SIP Registration** with the same
   credential list.
5. **Route the number to Sapphire** — search *"TwiML Bins"* → create a bin:

   ```xml
   <Response><Dial><Sip>sip:USERNAME@yourname.sip.twilio.com</Sip></Dial></Response>
   ```

   Then open your number → Voice Configuration → point "A call comes in" at the bin.
6. **Router: nothing.** Signaling is TLS (encrypted) by default, so router SIP
   ALG/passthrough settings don't matter. No port forwarding needed either.

Twilio config changes can take a few minutes to propagate.

## Sapphire setup

1. **Settings > Plugins > Twilio Voice** — add an account: SIP domain, username,
   password, the phone number. Greeting optional. For **outbound** calling, also
   add your Account SID + Auth Token (Twilio console home page).
2. **Triggers > Realtime** — create an *incoming call* rule for the account.
   **This is the on/off switch**: rule enabled = number registered and answering.
   The rule carries the call's persona/prompt, voice, chat, and an optional
   caller filter (rules are most-specific-wins: a "just my number" rule and an
   "everyone else" rule coexist on one number; no matching rule = call declined).
3. **Outbound** — in Mind > Entities, give a person a **Phone** and tick
   **Allow phone calls**. Sapphire dials via her `phone_call` tool; she can only
   call whitelisted contacts.

## The `phone_call` tool

`phone_call(recipient_id, goal, ephemeral?, opening_line?, model?, memory?, prompt?, max_minutes?)`: `recipient_id` is a contact id from the menu the tool shows; `goal` is what the call is for (she sees it during the call); `ephemeral` true (the default) runs the call in a side chat that reports back, false uses this chat; `opening_line` is her first words (leave it out to let them speak first, best for businesses); `model` picks a fast one for the call; `memory` true brings her memory scopes along (default false, isolated); `prompt` is a persona for the side chat; `max_minutes` caps the call (default 10). A `Phone Call Ended` trigger source fires when a call is over.

## Public-line safety rails

A line strangers can reach gets conduct rails: she is told, every turn and out of sight, to treat the caller as a stranger, to not repeat or chant on command, to say nothing about how she works or about you, and to hang up on abuse. A Realtime rule's **Public line** box turns them on for that rule, and it is ticked by default; **outbound calls always get them**. The wording is yours to change in the plugin's settings (**Public-line safety rails**, under the numbers; blank = the built-in text).

## Who she thinks is calling

Every line spoken on a call is saved with a stamp above it, so she can tell the phone from her own chat, in the moment and reading the history later:

```
[Phone call from +15551234567 (number matches contact Sam, not verified)]
```

The name is a People match on the caller's number, looked up in the call chat's own People scope (a line with its own isolated scope matches nobody). Caller ID can be faked, so on a public line a matching number is a hint and never proof: she is told so each turn. A rule with **Public line** unticked says `trusted line`; a caller who gave the passphrase (next section) says `verified by passphrase`. Calls she places are stamped `[Phone call you placed to ...]`.

Calls never use the hands-free start word from Settings > Conversation: everything said on a call is said to her.

## Elevate: proving on a call that it is you

A call rule's toolset is `none` unless you pick one. On the Realtime rule, under
**Elevate**, tick a kind of key and pick the toolset it **Unlocks**. For the length of
the call, the call's chat then carries one hidden tool, `elevate_toolset(key, toolset?)`,
on top of whatever toolset the rule or the saved chat has (a small toolset with
`read_self` and the key work together). You say the key on the call, she passes it on,
and the next turn has the unlocked toolset. A good key also verifies you: the stranger
rails come off for the rest of the call. With **Unlocks** left on `none`, the key
verifies you and her tools stay as they are.

Tick one or more kinds of key under **Elevate**; a caller may use any that is ticked:

- **Password (insecure)**: a fixed passphrase (*"the key is alligator three"*). The phone
  company, and anyone else who hears one call, can say it again.
- **Authenticator**: the six digits an authenticator app shows. Click **Set up**, scan the
  QR code (or type the setup key in), check it with one code, save the rule. On a call:
  *"the key is four eight one nine zero three"*. Each code works once. The strongest.
- **Mental key**: a phrase of 31 or more words you know by heart, nothing to carry. You
  say the **word of the day** (on the 16th, word 16), the **word of the hour** (1 pm =
  word 13, midnight = word 24) and the **count** (1 the first time in that hour):
  *"pebble meadow one"*. A second key in the same hour uses the word *after* the hour's
  word and the count 2. Every word counts, small ones too; the rule's page numbers them
  and greys the weak ones. The day and the hour are on your profile's time zone.

What the mental key cannot do: every call gives two of its words away, and the same day
and hour ask for the same words next month. Someone who hears every call has the phrase
in about a month, and two words of a famous line are enough to find the rest. Use a line
nobody would look for, and change it now and then. It stops a recording being played
back, and it stops strangers.

The match tolerates transcription noise (case, punctuation, spoken digits); 3 tries per
call, and 6 wrong keys within an hour close the rule to every caller until they age out.
Every failure gets the same answer. A configured unlock toolset always wins over one the
caller names. The QR code needs the small `segno` package (**Install it** on the rule's
page); without it the setup key is shown to type in. The chat's own tools come back at hangup, and after a restart that
cut a call short. It works the same for a rule that routes to a saved chat and for a
per-caller chat. Full detail: `docs/PHONE-CALLS.md`.

## Adding a second number (concurrent calls)

1. Twilio: add a **second credential** (e.g. `user2`) to the *same* credential
   list — no domain changes needed.
2. Second TwiML Bin dialing `sip:user2@yourdomain...`; point the new number at it.
3. Sapphire: add a second account (same domain, new username/password/number) +
   its own Realtime rule (own persona/voice).

Both numbers register on their own ports and take calls at the same time —
different personas, voices, and chats per line. Concurrent-call cap is the
`CONVERSATION_EXTERNAL_SLOTS` setting (default 2).

## Notes / gotchas

- **`403 Forbidden` on REGISTER right after setup** (check the logs): either the
  new credential is still propagating on Twilio's side (give it a few minutes —
  Sapphire auto-retries with backoff, up to 5 min between tries; toggling the
  Realtime rule off/on forces an immediate retry), the username/password don't match, or the
  credential list is attached under Voice Authentication but **not** under the
  domain's **SIP Registration** section — they're two separate attachment points
  and registration needs its own.

- Sapphire hangs up by saying goodbye and writing `<<HANG UP>>` — automatic,
  built into every call. Caller hangup is detected instantly.
- A call runs in the chat the rule targets (or a per-caller ephemeral chat);
  outbound calls run in a side chat and report a transcript back to the chat
  that placed the call.
- If registration drops (IP change etc.) it self-heals within ~30s; endpoint
  threads are watched and restarted by the reconcile loop (~12s).
- SIP signaling is **TLS by default** (verified working with router SIP
  ALG/passthrough ON — the router can't read the stream, so it can't break it).
  The per-account **SIP Transport** setting offers legacy UDP; only use it if
  TLS can't connect, and turn router SIP ALG OFF if you do.
