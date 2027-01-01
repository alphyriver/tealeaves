# Findings and checks

How to judge the numbers and readings: see how each was made, compare two models, and write down what you expect before you look.
You don't need these pages for everyday use.

## Where it is

**Checks** and **Findings** are in the menu, under Quality. The tag beside a heading on a person's page leads here too, through
**How this was made**, once its metric has been tested over several people.

## Checks: how far a reading is checked

**How far each metric is checked**, at the end of the Checks page, lists every metric with its status:

| Status | What it means |
|---|---|
| **Counted** | From the messages or a published word list, with no model involved |
| **Model, not checked** | Made by a model, with no second answer to compare yet |
| **Tested**, with a similar or a different ranking | A second model read the same people or conversations, and this is how alike the two came out |
| **Stable** or **Not stable across halves** | Whether a count ranks people alike in the earlier and the later half of each history |

**Made by** says how each metric is made, and names the model that made its current results or, before the first, the one that will.
What an outside model made isn't tested. A metric that it made on its own reads **Model, not checked**.

The second model is the reviewing model: an AI client that you connect. To start a check:

1. Go to Settings, Sharing, **Checks by the reviewing model**, and switch on the kinds you want.
2. On **Apps**, make a token that can do these checks, and connect your client with it.
3. Open the check on the Checks page, and copy the prompt it shows into your client.
4. Approve the first request of each kind on **Requests**.

The answers then appear on the Checks page. [Checks by the reviewing
model](../guides/outside-models-and-mcp.md#checks-by-the-reviewing-model) has more about each step.

## Findings: write down what you expect

1. Under **A new question**, write the question and what you expect to find. Choose the run it is about, if there is one.
2. Look at the numbers.
3. Under **Write what you found**, add the result.

The question and the expectation can't be changed after you save them. So you can always see what you expected before you knew.

## Runs

A run is one piece of work, such as counting messages or summarising a chat. **Runs**, further down on Findings, shows when each
happened and which models made it. **Pin** keeps a run's results after later runs replace them, so that you can compare the two, for
example before you switch a model. A pinned run can also be [exported](../guides/run-exports-and-notebooks.md#export-a-run).

## What it needs

Findings and runs work on any install. Checks by the reviewing model need a language model, an AI client, and the
[name-detection model](../guides/name-model.md), because conversation text leaves your server with stand-ins for the names the app finds, but a name [can be missed](../reference/how-names-are-replaced.md#known-limits).
[What can leave the server](../reference/name-checks.md#the-reviewing-models-check-tasks) says exactly what is sent.

## How far to trust it

Two models that agree are consistent. That doesn't make them right, as both can make the same mistake. A test over five people is a
hint and not proof. The status is about the metric over the whole sample, never about one person.

**Next:** the [metrics reference](../reference/metrics-reference.md) explains every metric, and
[compare two models](../install/tuning-models.md#compare-two-models) helps you choose one.
