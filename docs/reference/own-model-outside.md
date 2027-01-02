# When your own model is outside your network

Your own model reads your chats with the real names, but only at an address known to be on your network. This page says what happens
at any other, and how to set up the model gateway so that tealeaves can tell. Where it says that the gate stays shut, text goes all
the same on the privacy level [My own decision](how-names-are-replaced.md#my-own-decision) once the extra check is switched off.

## What changes at an outside address

If the model gateway sends `local-reader` to an address that isn't on a home network (a cloud model, say), or the gateway itself is
at such an address, the app treats it as outside: your own model reads stand-ins only, as if Settings said so, the extra check
doesn't run (it would show that model whatever the other passes missed), the gate stays shut, and **Settings, Models** says why. The
same holds when the gateway lists it without showing its address, or doesn't list it at all, as with only a `*` route. With the
name-detection model on, nothing is sent to your own model there without it: while the names service doesn't answer, or is itself
outside your network, those jobs wait, and Status and Ask say so. They wait in the same way while Presidio is switched on but
doesn't work (#454). A job whose own text the service takes but doesn't answer waits three times; after that its tries count, so it
can't hold up the others for ever. A job also fails, rather than send a name, when a saved name can't be read with this
`pseudonym.key`. One that was outside stays outside until the gateway says otherwise, however long that takes.

Decide with this in mind whether to run it at an outside address. Your contacts' names, saved finds, what the patterns, Presidio and
the name-detection model find, and capitalised words that could be a name are replaced, Presidio and the name-detection model where
they are switched on. Text for an outside model or a connected app gets one more pass, which your own model's text doesn't get: the
extra check. [The gate](name-checks.md#the-gate-before-free-text-goes-out), which goes by how many names are caught on your own
chats, doesn't hold these jobs either. So a name that the app doesn't know, such as a friend of one of your contacts, can be sent to
your own model there, with the conversation around it, above all when it is written all in small letters, all in capitals or in a
script without capital letters. Only a model on your own network keeps such names at home.

## While the app can't tell where it runs

Then it treats that model the same way: it reads stand-ins only, for summaries and for questions on Ask, the extra check doesn't run
and the gate stays shut (#464). That is so when the gateway answers without a list of its models, when the model's address or the
gateway's can't be looked up, and when the gateway hasn't answered for 30 minutes. Until then, the last answer decides whether a
text is prepared with names or with stand-ins, but a text with names isn't sent on the strength of it
([below](#the-check-right-before-each-request)). Jobs go on, or wait for the name check in the same way. **Settings, Models** says
what to check: the gateway has to list the model with an address on your network. A summary isn't made again for this alone. Those
written from stand-ins meanwhile are made again from names, the next time messages are imported for their chats, once the model is
known to be on your network. After you switch **What your own model reads** to real names, the app doesn't wait for an import: once
the model is known to be on your network, it writes again every summary from stand-ins that it can, also when the place was unknown
for a while in between.

## The check right before each request

A job prepares its text by where your own model was when that was last asked, up to a minute earlier. So before each request, also
when one is tried again, the app asks the model gateway once more where the model runs, and looks up the gateway's own address
(#480). When either isn't known to be on your network any more, that text isn't sent. The same text is sent with the stand-ins that
your own model gets at an outside address, which can miss a name, or not at all when Presidio, the name-detection model or the saved
finds can't be used though they should be. Stand-ins can be longer than the words they replace, so a text can be too long for the
model then. It isn't sent like that but put together again, shorter: a summary at once, anything else when the job is tried again.
What the same job asks the model after that, for the same result, has stand-ins too. The extra check asks in the same way, and what
needs it doesn't go out without it. The stand-ins that you can choose under **What your own model reads** for a model at home are
made even when one of those can't be used, so such a text counts as one that may hold names.

When the gateway doesn't answer that question, the text isn't sent and the job waits, without using up a try. If the gateway can't
be reached, every model job waits and Status says so. If it is there but too slow to answer (15 seconds, three times), or answers
with an error such as 429 or 500, as it may while it is busy, only that job waits, for a minute at a time. The same holds for a job
of the outside model whose text the extra check was to read. Once it hasn't answered the worker for 30 minutes either, the jobs go
on with stand-ins.

A small gap stays: the model or the gateway can move in the moment between the answer and the request, or while the model reads. The
model gateway also looks up the model's address by itself, so it could get another answer than the app did.

## What counts as your network

On a home network means this machine itself (loopback, `0.0.0.0/8` and `::`), link-local, `10.0.0.0/8`, `172.16.0.0/12`,
`192.168.0.0/16` and `fd00::/8`. Every other address counts as outside. That includes the addresses Tailscale gives
(`100.64.0.0/10`, which other VPNs and mobile providers use too, and `fd7a:115c:a1e0::/48`): point the gateway at the model's
address on your own network instead. It also includes ranges kept for tests, such as `198.18.0.0/15`, because a proxy tool that
hands out "fake IPs" answers for any public server with one of those. If yours is set to hand them out from one of your network's
own ranges, the app can't tell, so change that range. Conversations are counted in tokens before any name is replaced, so the model
server's own counter is asked only at an address on your network, which is looked up before each count (#480); anywhere else the
length is estimated here.

## Models that always read names

Some text is sent as it is, with the names in it, so it goes only to a model at an address on your network. The app asks the model
gateway where the model runs before every call, and sends nothing when that address or the gateway's own is outside or can't be
looked up from here, or when the gateway doesn't say (#408):

- **The embedding model** (`local-embed`) reads each conversation summary, each question on the Ask page, what you type on the
    Search page, each search from a connected app, topic names, and your messages (below). Without it, questions and search by
    meaning are off, topics aren't grouped, and Status, Ask and the Server settings say why. Once the model is on your network,
    summaries written meanwhile are indexed, and topics are grouped.
- **Your messages** go to that same model, for an index by meaning: those of everyone in your chats, groups included, whether you
    track them or not. It gets a few neighbouring messages at a time, with no name, date or chat title beside them. Chats and people
    you keep out, and chats that don't count, are never sent: what a request holds is read just before it. Of a passage with a very
    long message, only the first 4,000 characters are sent, and a line that stands in five or more conversations isn't sent. Without
    a graphics card, or where the app can't tell whether there is one (any model server but an Ollama), nothing is sent until you
    press **Start** in Settings, Models.
- **`model-bakeoff` and `slots-check`** send conversations as they are, so they stop when a model they would use is outside.

While the gateway itself doesn't answer, nothing is sent either, and the work waits. A gateway that is there but too slow to say
where the embedding model runs, or too busy (such as error 429 or 500), gets the same time as for a prompt
([as said before](#the-check-right-before-each-request)), and then only the job that needs that model waits (#565). A connected
app's search asks once, for 15 seconds, and is refused after that. Topics that were just found are stored at once and grouped later
while only the embedding model waits. Those of the outside model are also stored when a model server is down or the gate shuts just
then, so that it isn't paid for them twice. While the model's address or the gateway's can't be looked up, as when a container is
being replaced, questions and the readings that choose conversations by meaning wait too, for an hour at most. Then a question fails
and says why, and a reading goes on with an even spread of conversations. Indexing and grouping are done later, and a connected
app's search is refused. A gateway that only a proxy can find counts as not answering, since its key would go through the proxy, so
set an address for it that this machine can look up.

## Setting up the model gateway

The app goes by the addresses in the gateway's config. Give the address as `api_base`: a `base_url` is checked too, but never makes
a model count as on your network, since LiteLLM doesn't use it for embeddings.

- An `ollama/` or `ollama_chat/` model without an `api_base` counts as on your network, since LiteLLM then asks this machine. Ollama
    passes its cloud models, whose tag is `cloud` or ends in `-cloud`, on to its own servers, so these are outside whatever the
    address. A copy that you gave another name can't be told apart, so don't make one.
- If you set LiteLLM's own `OLLAMA_API_BASE`, put that address in `api_base` instead, so that the app can check it.
- Don't give a model of your own a `litellm_credential_name`: the credential can hold an address that the gateway doesn't show, and
    LiteLLM can use it before the model's own. Such an embedding model counts as not listed, and such a `local-reader` as outside.
    Put its address and key on the model instead.
- Never set `api_base` under `litellm_settings`: LiteLLM then sends every Ollama model there, even one with an `api_base` of its
    own, and the app can't see it. The same goes for `use_litellm_proxy` there and `USE_LITELLM_PROXY` in its environment, which
    send every model to another LiteLLM.
- Never put an address, a provider, a credential or fallbacks in `default_litellm_params` under `router_settings` either: they go
    before every model's own.

### Fallbacks

LiteLLM can fall back to another model when one is down. The app only knows where the model it named runs, so every request also
says `disable_fallbacks`, which LiteLLM 1.115.1 obeys for chat and embeddings. The `fallbacks` under `router_settings` and
`litellm_settings` do nothing for tealeaves. LiteLLM still follows `fallbacks` set on a model itself, under its `litellm_params`,
and sends a copy of each chat to its `silent_model`, so a model with either never counts as on your network. With a gateway other
than LiteLLM, make sure that it never passes text on to another model by itself.

### A proxy

A proxy that `HTTP_PROXY` or `ALL_PROXY` names in the container never gets text that was prepared with real names. The app goes
straight to the model gateway, the model server and the names service, and uses the proxy only for a gateway or a model server that
is outside your network, which get stand-ins for the names the app finds. Text to check for names is never sent to a names service
outside your network. Its privacy check then says so and stays shut, so nothing goes to an outside model. The app can't see the
environment of LiteLLM's own container: if you set a proxy there, list your models' addresses in its `NO_PROXY`.

**Next:** [local models](../install/local-models.md), or [how names are replaced](how-names-are-replaced.md).
