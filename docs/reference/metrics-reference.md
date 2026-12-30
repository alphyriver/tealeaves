# Metrics reference

What every number and rating in tealeaves means, the research it rests on, how much to trust it, and what could replace or check it. First written 2026-12-18 and kept in step with the code in `app/` since.

**How to read the "Evidence" column**

- **Exact**: a count or ratio of what is in the data. True by definition; whether it *means* anything is a separate question.
- **Strong**: replicated, with validated instruments or large samples.
- **Moderate**: real effects in a few studies, or a validated method used outside the setting it was tested in.
- **Weak**: small effects, small samples, or validity disputed.
- **None**: no study links this measure to the thing it is meant to show. Keep it as a description, not an interpretation.

Two rules follow from the research below and are already in the design: compare a person with their own past rather than with other people, and show every rating with its evidence.

## Check status (built in #36)

Each metric carries a status that says how far it has been checked, worked out from stored results and never set by hand:

- **Counted**: an exact count or ratio, or a count of words from a published list. Nothing to check against another rater.
- **Model, not checked**: made by a model, with no second model's answers to compare yet.
- **Tested on 7 people: similar ranking**: the local model and the reviewing model, through the MCP server, rank the people or conversations both had read alike: a rank agreement (Spearman) of 0.5 or more. A yes or no, and a choice, read **similar answers** instead, by a Cohen's kappa of 0.4 or more (moderate from 0.41, Landis and Koch 1977). Either way, over at least 5 people or conversations. The reviewing model is the one its MCP client reported, which the app can't verify.
- **Tested on 7 people: different ranking** (or **different answers**): the same comparison falls short. The figure is shown either way.

The status belongs to the metric over that sample, not to any one person or conversation, so it shows on the Checks page only, with the size of the sample and the date of the last check. Two models coming out similar shows they are consistent, not that they are right: models can share the same errors (Peters and Matz 2024). There is no status for the owner's own sample: the app's readings are checked between models, not against the owner's ratings (#39).

A page about a person compares that person only. Beside a score both models gave, the person page shows **Both models: 3 of 5** or **Models differ: 5 and 4**, the local model's score first. A heading there says who read the section: **Counted**, **Read by two models**, or **Model, not checked**.

The status is worked out again after each conversation-summary or person-label run, each time a batch the reviewing model answers finishes, and when the worker starts. A row is stored only when a metric's status or figure changes, with the run (and check batch) it came from. The checks page lists every metric, and the regression check reports the statuses that changed between two runs.

## Where reading people from chats is weak evidence

Every rating of a person in tealeaves is read from chats by a model, and checked only against another model. Read the ratings with these limits in mind:

- **The chats show a relationship, not a person.** People write differently to different people. What someone is like in their messages to you mixes who they are, how they are with you, and who is reading them (Kenny 1994: a judgement of a person carries the target's, the judge's and the relationship's share). So a rating says how a person comes across in their chats with you, not what they are like in general.
- **Reading traits from text is modest at best.** Across studies, traits read from social-media traces correlate about 0.34 with people's own reports (Settanni et al. 2018). Language models with no training, from 200 posts each, reached about 0.29, and were biased in set ways (Peters and Matz 2024). Differences between people say more than any one person's number, and a single score is rough.
- **Two models agreeing doesn't make them right.** Models can share errors (Peters and Matz 2024). How well a model labels also varies a lot from task to task, so each task needs its own check against a reference (Pangakis et al. 2023). That is why every metric below has its own status, and why a status says "similar", never "correct".
- **There is no human reference.** Since #39 the app doesn't ask the owner for ratings, so nothing here is checked against how people see themselves or each other.
- **The samples are small.** The checks compare from 5 people or conversations up. With 5, a rank agreement of 0.5 happens by chance about 22% of the time (13% with 7, 7% with 10). Treat a "similar" over a handful of people as a hint, and look at the number behind it.

The table below names the local model for everything a language model reads, as that is the default. A job can be routed to an outside model instead. The Checks page then names the model that made the results stored now: the local model, the outside model, or both. What an outside model made isn't compared with the reviewing model's answers. So where both made some, a figure says that it is about the local model's results only, and where the outside model made them all, the metric reads **Model, not checked**.

<!-- check-status: made from tealeaves.check_status.REGISTRY; keep in step with reference_table() -->

| Metric | Made by | Status it starts with | Checked against |
|---|---|---|---|
| Messages, words and turns | Counted exactly from the messages | Counted | not needed |
| Share of your messaging | Counted exactly from the messages | Counted | not needed |
| Days active and conversations | Counted exactly from the messages | Counted | not needed |
| Reply time | Counted exactly from the messages | Counted | not needed |
| Questions and unanswered messages | Counted exactly from the messages | Counted | not needed |
| Emoji | Counted exactly from the messages | Counted | not needed |
| Tie strength | Counted exactly from the messages | Counted | not needed |
| Style matching | Counted with published word lists | Counted | Its own earlier and later halves of each history (stability) |
| Formality words | Counted with published word lists | Counted | The reviewing model's formality rating of each person, from the traits check |
| Politeness in English messages | Counted with published word lists | Counted | The reviewing model's politeness ratings (your messages); The reviewing model's politeness ratings (their messages) |
| Values words | Counted with published word lists | Counted | not needed |
| What the words are about | Counted with published word lists | Counted | not needed |
| Mood of the messages | A classifier model | Model, not checked | nothing yet |
| Emotions in the messages | A classifier model | Model, not checked | nothing yet |
| Formality from a classifier model | A classifier model | Model, not checked | The reviewing model's formality rating of each person, from the traits check |
| Follow-up questions in conversations | The local model | Model, not checked | The reviewing model's conversation labels (follow-up questions you asked); The reviewing model's conversation labels (follow-up questions they asked) |
| Personal sharing in conversations | The local model | Model, not checked | The reviewing model's conversation labels (times you shared something personal); The reviewing model's conversation labels (times they shared something personal) |
| Disagreements in conversations | The local model | Model, not checked | The reviewing model's conversation labels (whether the two sides disagreed) |
| Conversation summaries | The local model | Model, not checked | nothing yet |
| Topics | The local model | Model, not checked | nothing yet |
| Follow-ups | The local model | Model, not checked | nothing yet |
| Openness | The local model | Model, not checked | The reviewing model's trait ratings |
| Conscientiousness | The local model | Model, not checked | The reviewing model's trait ratings |
| Extraversion | The local model | Model, not checked | The reviewing model's trait ratings |
| Agreeableness | The local model | Model, not checked | The reviewing model's trait ratings |
| Emotional stability | The local model | Model, not checked | The reviewing model's trait ratings |
| Directness | The local model | Model, not checked | The reviewing model's trait ratings |
| Warmth | The local model | Model, not checked | The reviewing model's trait ratings |
| Formality | The local model | Model, not checked | The reviewing model's trait ratings |
| Writes at length | The local model | Model, not checked | The reviewing model's trait ratings |
| Humour | The local model | Model, not checked | The reviewing model's trait ratings |
| Asks questions | The local model | Model, not checked | The reviewing model's trait ratings |
| Responsiveness | The local model | Model, not checked | The reviewing model's trait ratings |
| Politeness | The local model | Model, not checked | The reviewing model's trait ratings |
| Self-disclosure | The local model | Model, not checked | The reviewing model's trait ratings |
| Closeness | The local model | Model, not checked | The reviewing model's trait ratings |
| Interests | The local model | Model, not checked | nothing yet |
| What seems to matter to them | The local model | Model, not checked | nothing yet |
| Humour styles | The local model | Model, not checked | nothing yet |
| Conflict handling | The local model | Model, not checked | The reviewing model's conflict style for each person, from the traits check |
| Your own profile | The local model | Model, not checked | nothing yet |

<!-- /check-status -->

## Activity and rhythm

| Metric | How tealeaves computes it | Research basis | Evidence | Reuse or check with |
|---|---|---|---|---|
| Messages, words, active days, sessions per day | Counts from `messages` and `sessions` (`analysis/stats.py`) | Frequency and recency are among the strongest tie-strength cues (Gilbert and Karahalios 2009) | Exact as counts; moderate as a closeness proxy | The models' closeness reading (#37) |
| Session | New session after a gap of 3 hours (`analysis.session_gap_hours`) | None. The 3-hour gap is a convenience choice | None | Run the stats at 1, 3 and 6 hours and keep only conclusions that survive all three |
| Session length median | Median messages per session | None directly | Exact | |
| Hour-of-day and weekday profile | Computed on query | Descriptive | Exact | |
| Gap since last contact | Days since last message | Recency is a tie-strength cue (Gilbert and Karahalios 2009) | Exact; moderate as a closeness proxy | The models' closeness reading (#37) |
| Share of your messaging per person (built, archived issue 91) | Each person's share of the words and messages you sent one to one, per month and quarter (`share_of_my_words`, `share_of_my_messages`); for you, the share held by your top 5, 15 and 50 (`top5_share` ...) and the share of all your words that went to group chats (`group_share`), in `analysis/stats.py`. People shows the last 12 months as a curve with Dunbar's figures as a reference, and each person's circle (5, 15, 50, 150) | Dunbar 2020: personal networks form layers of about 5, 15, 50 and 150; the closest 5 get about 40% of social effort and the closest 15 about 60% | Moderate (many datasets; layer sizes vary by person) | Built (archived issue 198): People shows the rank agreement (Spearman) between each person's share of your words over the last 12 months and the local model's latest closeness reading, once 10 people have one |
| Tie strength (built, archived issue 92) | Per person you talk to one to one, six cues: days since you last talked and since your first message (both counted to the newest message in the archive), words exchanged in the last 90 days and all time, the share of summarised conversations where either of you shared something personal (from the summary counts, at least 3), and how evenly you take turns starting (at least 4 conversations). Days and words on a log scale, each cue standardised across everyone, then averaged with equal weights; a missing cue is left out of that person's mean (`tie_strength` and `tie_*`, period `all`, in `analysis/stats.py`). The person page shows the rank among everyone and each cue against the median, beside the models' closeness reading | Gilbert and Karahalios 2009: days since last communication (β −0.76) and since first (β 0.76) were the strongest predictors, then words exchanged; strong and weak sorted 87.2% of the time. Jones et al. 2013: interaction frequency alone told closest friends apart nearly as well as a full model (82% against 84%). Dawes 1979: equal weights on standardised predictors hold up close to fitted weights out of sample | Moderate (one platform per study, survey ground truth) | Rank agreement (Spearman) with the local model's latest closeness reading, shown once 10 people have one. The weights stay equal: fitting them would need your own ratings, which the app doesn't ask for (#39) |

## Balance and responsiveness

| Metric | How tealeaves computes it | Research basis | Evidence | Reuse or check with |
|---|---|---|---|---|
| Initiation ratio | Share of sessions you started, per person | None found for texting. Reciprocity matters in relationship theory, but no study validates this ratio as a measure of it | None | Descriptive only. Nothing checks whether it goes with closeness |
| Reply latency median | Median time to the first reply after the other side's turn, within a session | Templeton et al. 2022: fast turn gaps signal connection in *spoken* talk. Avrahami and Hudson 2006: whether someone replies to an IM within minutes is predicted mostly by what they are doing on their computer, not by who wrote | Weak for texting: latency mostly reflects availability | Compare against your calendar or a work/non-work flag before reading it as interest |
| Word share | Your words divided by both sides' words | None | None | Descriptive only |
| Question ratio | Share of messages with a question mark or a Singlish/Chinese question particle | Huang et al. 2017: asking more questions raises liking | Moderate | |
| Follow-up question rate | Local LLM counts questions that build on the other side's last message, per session (`prompts/session_summary.md`) | Huang et al. 2017: follow-up questions drive the liking effect, more than other question types | Moderate to strong for the construct; the LLM tagger is unvalidated | Hand-label 50 sessions and measure agreement |
| Left-unanswered rate | Share of sessions whose last turn got no reply | None | None | Descriptive only |

## Tone

| Metric | How tealeaves computes it | Research basis | Evidence | Reuse or check with |
|---|---|---|---|---|
| Sentiment mean and negative share | XLM-T sentiment model (`cardiffnlp/twitter-xlm-roberta-base-sentiment`), -1 to 1 per message | Barbieri et al. 2022: trained on about 200M tweets in 30+ languages, fine-tuned for sentiment in 8 languages (Arabic, English, French, German, Hindi, Italian, Portuguese, Spanish). Not Chinese, and nothing tested on Singlish | Moderate as "tone of the text" in English; unknown for Chinese and Singlish. Weak as a measure of how anyone *felt*: within-person links between text and self-reported mood are small (Carlier et al. 2022: r of 0.05 to 0.10 for typed text; Fisher et al. 2025: per-person R² about 0.10) | A second model's labels of a sample of messages; the daily mood check-in that could have been compared was taken off in #39 |
| Emotion mix (#19) | Set `analysis.classifier.emotion_model` (off by default) to `tabularisai/multilingual-emotion-classification`, then `tealeaves rescore`. Each message is counted under the one emotion with the highest probability when it reaches 0.5 (the model's own threshold), otherwise as neutral. Shown as the share of each side's scored messages, over all time, per quarter in the rollups (`emotion_scored`, `emotion_<label>_count`). Labels: anger, contempt, disgust, fear, frustration, gratitude, joy, love, sadness, surprise, and neutral | Borisov 2026: xlm-roberta-base fine-tuned on LLM-written messages in 23 languages, English and Mandarin among them; F1 0.84 (micro) on a held-out set of the same synthetic data. Common English models are trained on Reddit comments instead (GoEmotions, Demszky et al. 2020) | Weak until checked: no per-language figures, no test on real chats or Singlish, and a message with two emotions counts under the stronger one only | What it can tell: which emotions come up more often with one person than another, and changes over quarters. What it can't: how anyone felt, or one message's emotion. Check against the reviewing model's labels on a pseudonymised sample of messages (the check status, #36) |
| Emoji rate | Emoji per 100 words | None as a psychological signal | Exact | Descriptive only |
| Style matching (LSM) | Ireland and Pennebaker's formula over nine function-word categories, per session, both sides need at least 5 words | Ireland and Pennebaker 2010; Ireland et al. 2011: matching predicted mutual interest after 40 speed dates (odds ratio 3.05) and which of 86 couples were still together three months later (odds ratio 1.95). Müller-Frommeyer et al. 2019 (rLSM): computing it over whole conversations inflates scores; turn-by-turn matching suits chat better | Moderate (small samples, but replicated and simple) | The word lists are a small hand-made set, not the LIWC dictionaries (the Chinese two-character words match since stats version 2). Turn-by-turn matching is now built beside it (next row) |
| Style matching turn by turn (built, archived issue 93) | rLSM (Müller-Frommeyer et al. 2019): each reply against the turn it answers, Ireland and Pennebaker's formula per category on the two turns' rates, a category neither turn used left out; averaged per week, month, quarter and overall, in each direction: `style_matching_turn.sent` (your replies matching them) and `.received` (theirs matching you). Singlish particles (lah, leh, lor, meh, sia, liao, hor, mah, ah) are matched the same way as their own category, `style_matching_particles.*`, apart from the composite. Two checks across people, written for you once 5 people have at least 10 scored pairs: rank agreement with the per-session score (`style_matching_turn_vs_session`) and between the earlier and later half of each person's pairs (`style_matching_turn_halves`) | Müller-Frommeyer et al. 2019: median rLSM .17 against LSM .82 on the same talk; related but distinct, so the two shouldn't agree exactly. Danescu-Niculescu-Mizil et al. 2011: on 215,000 Twitter conversations, accommodation is directional, and one side often adapts more than the other | Moderate for English; untested for Singlish and Chinese, and no study covers the particles | Stability across halves, which sets the check status of style matching since #38: Stable across halves at a rank agreement of 0.5 or more between each person's earlier and later halves (over at least 5 people with 10 scored turn pairs in each half), otherwise Not stable across halves; agreement with the per-session score |
| Formality (#18) | Two measures, both kept in the rollups. The word list: the ratio of formal to informal marker words (`formality.*`). The model, when `analysis.classifier.formality_model` is set (off by default) to `s-nlp/mdistilbert-base-formality-ranker`, then `tealeaves rescore`: the probability that a message is formal, on English messages only, averaged per side over quarters and all time (`formality_model.*`, and your own per person against your average, `formality_model_diff`) | Pavlick and Tetreault 2016: simple word-based formality scores correlate only 0.16 to 0.35 with human ratings; their trained model reaches 0.48 to 0.75. Dementieva et al. 2023: mDistilBERT fine-tuned on X-FORMAL (English from GYAFC, French, Italian, Portuguese), 86.6% accuracy on English; not trained on Chinese or Singlish | Word list weak as built; the model untested on chat until checked | Both are set against the reviewing model's formality rating of each person from the traits check: the rank agreement (Spearman) with each person's formality in their messages to you, over at least 5 people; at 0.5 or above Checks says similar ranking, below it different ranking. The MCP self profile reports the model's formality only once its ranking is similar and closer than the word list; until then, the word list's |

## Ratings from the local LLM

All of these come from `prompts/person_labels.md` and `prompts/self_profile.md`: the local model reads session summaries and a sample of messages and returns a 1 to 5 score with evidence and a confidence. The confidence is the number the model gives itself, held down where little backs the rating: 0.5 at most where one conversation does, 0.7 where two do, 0.4 where its quote isn't found word for word, and never above 0.9. It isn't a measured chance of being right, so pages show it only under How this was made, the Grafana dashboard says whose number it is, and neither gives a percentage. None of the model's numbers has been checked against anything yet.

Since #37 a second model can rate the same people. When the `check_traits` route is set to `mcp`, the reviewing model reads the same summaries (pseudonymised, through the MCP server) and returns the five traits, the six style ratings, responsiveness, politeness, self-disclosure and closeness for each person. The checks page compares the two raters per rating: Spearman rank agreement across people, the average gap on the rating's own scale, and similar ranking (rank agreement of at least 0.5) or different ranking once at least five people have both ratings. Two models coming out similar shows the rating is consistent between readers, not that it is right about the person.

| Rating | Research basis | Evidence | Reuse or check with |
|---|---|---|---|
| Closeness (1 to 7, built in #37) | Aron, Aron and Smollan 1992: the Inclusion of Other in the Self scale, one item of seven overlapping circles, test-retest r = 0.83 over two weeks and correlated with longer closeness measures. The model reads personal talk, sharing, reliance and plans in the summaries, not message counts | Strong for the scale as a self-report; an LLM reading it from summaries is unvalidated | Compare the local model with the reviewing model on the checks page |

| Rating | Research basis | Evidence | Reuse or check with |
|---|---|---|---|
| Big Five | Park et al. 2015: a model trained on 66,732 Facebook users agreed with self-reports and was stable over 6 months. Settanni et al. 2018 meta-analysis: pooled r = 0.34 between social-media traces and self-reported traits, higher when several kinds of trace are combined. Peters and Matz 2024: GPT-3.5 and GPT-4 with no training, from 200 posts each, averaged r = 0.29 with self-reports, underrated conscientiousness and agreeableness, overrated neuroticism, and were less accurate for men | Moderate across many people; any one person's score is rough | Contacts: the reviewing model rates the same people from the same summaries (#37) and the checks page sets the two raters side by side; the TIPI form on a person's page (archived issue 54) was taken off in #39, and its storage went in #232. Self (archived issue 162): the You page shows the model's reading of you on its 1 to 5 scale; the IPIP-NEO-120 was dropped from 0.7.0 (owner, 2026-12-20) |
| Communication style (directness, warmth, formality, verbosity, humour frequency, question-asking) | These are visible in the text, but no study validates an LLM scoring them on a 1 to 5 scale | Moderate in principle; unvalidated as built | The reviewing model rates the same people from the same summaries (#37), which sets each one's check status. Formality is also set against the word list and a trained model (#18). Verbosity and question-asking can be counted directly instead (words per message, the question ratio) |
| Responsiveness | Laurenceau et al. 1998: in two diary studies (5,449 interactions), disclosure built intimacy partly through *perceived partner responsiveness*. Huang et al. 2017 on follow-ups | Strong for the construct; LLM scoring unvalidated | The reviewing model's rating of the same people (#37), which sets its check status. Owner ratings of how understood you feel aren't asked for (#39) |
| Politeness (built for English, archived issue 94) | Danescu-Niculescu-Mizil et al. 2013: politeness strategies (gratitude, hedging, apologising, direct questions) can be detected reliably in requests. Built in `analysis/wording.py`: 18 of the 20 strategies in their Table 3 found with plain patterns (the two sentiment-lexicon strategies need a licensed list), each English message scored as the sum of the Table 3 ratings of the strategies it holds; `politeness.sent` and `.received` are the mean per English message (month, quarter, all time), with each strategy's count for all time. Chinese and Singlish messages aren't scored. The person page shows both sides and the strategies used most. The LLM's 1 to 5 politeness rating stays beside it | Moderate to strong in English requests (a classifier on these features came within 3 points of people on Wikipedia requests); untested on chat messages that aren't requests | Built in #38: where the `check_politeness` route is `mcp`, the reviewing model rates each side of 40 English conversations 1 to 5 from the pseudonymised conversation (each side needs 2 English messages or more). Per side, the rank agreement (Spearman) between the reviewing model's rating and the mean word-list score of that side's English messages in the conversation, over at least 5 conversations; at 0.5 or above the two agree. Until then the metric stays descriptive |
| Self-disclosure | Collins and Miller 1994 meta-analysis: disclosure and liking feed each other. Laurenceau et al. 1998: emotional disclosure predicts intimacy more than factual | Moderate to strong for the construct; frequency is easier to judge than depth | The reviewing model's rating of the same people (#37) for the person-level score, and its conversation labels for the counts of personal sharing (#41), which set their check statuses |
| Personal values (Schwartz) (dictionary built, archived issue 94) | Boyd et al. 2015. Ponizovskiy et al. 2020: the Personal Values Dictionary correlated with self-reported values for 7 of 10 values, at about 0.1 to 0.3 in essays | Weak to moderate | Counted in `analysis/wording.py` per 1,000 words of English messages (the dictionary is English), per person (both sides) and for you, month, quarter and all time (`values_<value>.sent`, `.received`). The authors publish the dictionary with their study materials but state no licence, so it isn't in the repository: download it and name the .dic file in `analysis.values_dictionary`; without one, values aren't counted, and a file that can't be read leaves values out (the person page says why) while every other count goes on. The LLM's values reading stays on the person page, marked as the local model's (it is AI-derived, which the owner chose to keep on 2026-12-20). Compare with your own values questionnaire if you take one |
| Humour styles | Martin et al. 2003 (Humor Styles Questionnaire). Ruch and Heintz 2017: the questionnaire's construct validity is limited and it adds nothing to well-being once non-humour content is controlled | Weak, even as a self-report | Kept, marked experimental where it shows. The reviewing model doesn't rate it, so it stays AI, not checked |
| Conflict handling (#18) | Five-style models (Thomas-Kilmann, Rahim's ROCI-II) are self-report questionnaires; none is validated for reading from chat text | None for text | Kept, since it is AI-derived (owner, 2026-12-20), with a check: in the traits check the reviewing model also picks the person's style from the same summaries, or says it can't tell. Cohen's kappa between the two styles over the people both gave one (at least 5); at 0.4 or more Checks says similar answers, below it different answers. The check also counts how many of the people the local model labelled the reviewing model found unclear: if that is most of them, the label claims more than the conversations show, and it is renamed to what it measures |

**Left out on purpose** (from the design doc): MBTI, dark-triad traits, attachment style and anything diagnostic.

## Content and memory

Session summaries, topics, follow-ups and interests are utilities, not psychological measures. Judge them by spot checks: read 20 summaries against the sessions and note the errors.

## Closeness (tie strength is built: see Activity and rhythm)

| Measure | Research basis | Evidence | Ground truth |
|---|---|---|---|
| Hours to friendship | Hall 2019: about 40 to 60 hours for a casual friend, 80 to 100 to become a friend, over 200 for a close friend; relaxed time counts, work time much less | Moderate (two studies, self-reported hours) | Needs calls and in-person time, so phase 2 |
| Closeness by the models (built in #37 and #39) | The Inclusion of Other in the Self circles (Aron et al. 1992), read by the local model from the summaries (`person_labels` v4) and by the reviewing model through the MCP server, shown at the top of a person's page with the rater named. As a self-report the scale is strong: Gächter et al. 2015 found it correlates 0.41 to 0.82 with longer closeness measures and about 0.85 with a composite. A model reading it from text is untested | Strong for the scale; none for a model reading it | The reviewing model's reading of the same summaries (a status from #36), and tie strength: the person page and People set the model's closeness against tie strength and each person's share of your words by rank agreement. That shows how far the model's closeness follows the counts, not whether either is right |
| Your own closeness rating (archived issue 54, no longer asked for since #39) | The same scale, which you answered on a person's page | Strong for a one-item measure | The ratings you gave were deleted with their table in #249 |

## Language dimensions (LIWC-style, built in #19)

Tausczik and Pennebaker 2010 review what word categories reveal: pronoun use tracks attention and status, emotion words track tone. These are probabilistic clues that miss sarcasm and context. The LIWC dictionaries are licensed, not open. Empath (Fast et al. 2016) is open source (MIT) and its categories correlate at 0.906 on average with similar LIWC categories. Neither has been tested on Singlish.

| Metric | How tealeaves computes it | Research basis | Evidence | What it can and can't tell |
|---|---|---|---|---|
| Word categories (Empath) | 16 of Empath's categories (positive and negative emotion, affection, swearing, family, friends, home, work, school, money, achievement, leisure, food and eating, sleep, health, religion), counted in English messages: each token that is in a category's list adds one to it, once per category. Hits per 1,000 English words for each side, over all time on the person page; kept per quarter too (`empath_words`, `empath_<category>_count`). The word lists are copied from the empath-client package (`app/tealeaves/analysis/lexicons`, MIT) | Fast et al. 2016: categories grown from seed words with an embedding of fiction, pruned by crowd workers; 0.906 average correlation with matching LIWC categories | Moderate for English prose; untested on chats and Singlish; a word counts whatever its sense | Can tell: which topics and tones come up more with one person than another, and shifts across quarters. Can't tell: what a single message means, or anything about Chinese messages |

## Sources

- Aron, A., Aron, E. N., & Smollan, D. (1992). Inclusion of Other in the Self Scale and the structure of interpersonal closeness. *Journal of Personality and Social Psychology, 63*(4), 596–612.
- Avrahami, D., & Hudson, S. E. (2006). Responsiveness in instant messaging: predictive models supporting inter-personal communication. *CHI 2006*. [PDF](https://www.interruptions.net/literature/Avrahami-CHI06-p731-avrahami.pdf)
- Barbieri, F., Espinosa Anke, L., & Camacho-Collados, J. (2022). XLM-T: Multilingual language models in Twitter for sentiment analysis and beyond. *LREC 2022*, 258–266. [Code](https://github.com/cardiffnlp/xlm-t)
- Borisov, V. (2026). Multilingual multi-label emotion classification at scale with synthetic data. [arXiv:2604.12633](https://arxiv.org/abs/2604.12633)
- Boyd, R. L., et al. (2015). Values in words: Using language to evaluate and understand personal values. *ICWSM 2015*.
- Carlier, C., et al. (2022). In search of state and trait emotion markers in mobile-sensed language: Field study. *JMIR Mental Health, 9*(2), e31724. [Article](https://pmc.ncbi.nlm.nih.gov/articles/PMC8881775)
- Collins, N. L., & Miller, L. C. (1994). Self-disclosure and liking: A meta-analytic review. *Psychological Bulletin, 116*(3), 457–475. [Abstract](https://pubmed.ncbi.nlm.nih.gov/7809308/)
- Danescu-Niculescu-Mizil, C., Gamon, M., & Dumais, S. (2011). Mark my words! Linguistic style accommodation in social media. *WWW 2011*. [arXiv](https://arxiv.org/pdf/1105.0673)
- Danescu-Niculescu-Mizil, C., et al. (2013). A computational approach to politeness with application to social factors. *ACL 2013*. [Project page](https://www.cs.cornell.edu/~cristian/Politeness.html)
- Demszky, D., et al. (2020). GoEmotions: A dataset of fine-grained emotions. *ACL 2020*.
- Dementieva, D., Babakov, N., & Panchenko, A. (2023). Detecting text formality: A study of text classification approaches. *RANLP 2023*. [Article](https://aclanthology.org/2023.ranlp-1.31/)
- Dunbar, R. I. M. (2020). Structure and function in human and primate social networks. *Proceedings of the Royal Society A, 476*, 20200446. [Article](https://pmc.ncbi.nlm.nih.gov/articles/PMC7482201)
- Fast, E., Chen, B., & Bernstein, M. (2016). Empath: Understanding topic signals in large-scale text. *CHI 2016*. [arXiv](https://arxiv.org/abs/1602.06979v1)
- Fisher, H., et al. (2025). Using natural language processing to track negative emotions in the daily lives of adolescents. Preprint. [Article](https://pmc.ncbi.nlm.nih.gov/articles/PMC12047991)
- Gächter, S., Starmer, C., & Tufano, F. (2015). Measuring the closeness of relationships: A comprehensive evaluation of the "Inclusion of the Other in the Self" scale. *PLoS ONE, 10*(6), e0129478. [Article](https://pmc.ncbi.nlm.nih.gov/articles/PMC4466912/)
- Dawes, R. M. (1979). The robust beauty of improper linear models in decision making. *American Psychologist, 34*(7), 571–582. [PDF](https://www.cmu.edu/dietrich/sds/docs/dawes/the-robust-beauty-of-improper-linear-models-in-decision-making.pdf)
- Gilbert, E., & Karahalios, K. (2009). Predicting tie strength with social media. *CHI 2009*. [PDF](https://collablab.northwestern.edu/CollabolabDistro/nucmc/GilbertKarahalios-PredictingTieStrength-CHI09.pdf)
- Jones, J. J., Settle, J. E., Bond, R. M., Fariss, C. J., Marlow, C., & Fowler, J. H. (2013). Inferring tie strength from online directed behavior. *PLOS ONE, 8*(1), e52168. [Article](https://pmc.ncbi.nlm.nih.gov/articles/PMC3534669)
- Gosling, S. D., Rentfrow, P. J., & Swann, W. B. (2003). A very brief measure of the Big-Five personality domains. *Journal of Research in Personality, 37*(6), 504–528.
- Hall, J. A. (2019). How many hours does it take to make a friend? *Journal of Social and Personal Relationships, 36*(4), 1278–1296. [Article](https://journals.sagepub.com/doi/10.1177/0265407518761225)
- Huang, K., Yeomans, M., Brooks, A. W., Minson, J., & Gino, F. (2017). It doesn't hurt to ask: Question-asking increases liking. *Journal of Personality and Social Psychology, 113*(3), 430–452. [PDF](https://gwern.net/doc/psychology/novelty/2017-huang.pdf)
- Ireland, M. E., & Pennebaker, J. W. (2010). Language style matching in writing: Synchrony in essays, correspondence, and poetry. *Journal of Personality and Social Psychology, 99*(3), 549–571.
- Ireland, M. E., et al. (2011). Language style matching predicts relationship initiation and stability. *Psychological Science, 22*(1), 39–44. [PDF](https://sites.socsci.uci.edu/~lpearl/courses/readings/IrelandEtAl2011_RelationshipPrediction.pdf)
- Johnson, J. A. (2014). Measuring thirty facets of the five factor model with a 120-item public domain inventory: Development of the IPIP-NEO-120. *Journal of Research in Personality, 51*, 78–89.
- Kenny, D. A. (1994). *Interpersonal perception: A social relations analysis*. Guilford Press.
- Landis, J. R., & Koch, G. G. (1977). The measurement of observer agreement for categorical data. *Biometrics, 33*(1), 159–174.
- Laurenceau, J.-P., Feldman Barrett, L., & Pietromonaco, P. R. (1998). Intimacy as an interpersonal process. *Journal of Personality and Social Psychology, 74*(5), 1238–1251. [PDF](https://www.affective-science.org/pubs/1998/LaurenFBPl1998.pdf)
- Martin, R. A., Puhlik-Doris, P., Larsen, G., Gray, J., & Weir, K. (2003). Individual differences in uses of humor: Development of the Humor Styles Questionnaire. *Journal of Research in Personality, 37*(1), 48–75.
- Müller-Frommeyer, L. C., Frommeyer, N. A. M., & Kauffeld, S. (2019). Introducing rLSM: An integrated metric assessing temporal reciprocity in language style matching. *Behavior Research Methods, 51*, 1343–1359. [Article](https://link.springer.com/article/10.3758/s13428-018-1078-8)
- Pangakis, N., Wolken, S., & Fasching, N. (2023). Automated annotation with generative AI requires validation. [arXiv:2306.00176](https://arxiv.org/abs/2306.00176)
- Park, G., et al. (2015). Automatic personality assessment through social media language. *Journal of Personality and Social Psychology, 108*(6), 934–952.
- Pavlick, E., & Tetreault, J. (2016). An empirical analysis of formality in online communication. *TACL, 4*, 61–74. [Article](https://aclanthology.org/Q16-1005/)
- Peters, H., & Matz, S. C. (2024). Large language models can infer psychological dispositions of social media users. *PNAS Nexus, 3*(6), pgae231. [Article](https://pmc.ncbi.nlm.nih.gov/articles/PMC11211928/)
- Ponizovskiy, V., et al. (2020). Development and validation of the Personal Values Dictionary. *European Journal of Personality, 34*(5), 885–902. [Record](https://eprints.lancs.ac.uk/id/eprint/145313)
- Ruch, W., & Heintz, S. (2017). Experimentally manipulating items informs on the (limited) construct and criterion validity of the Humor Styles Questionnaire. *Frontiers in Psychology, 8*, 616. [Article](https://pmc.ncbi.nlm.nih.gov/articles/PMC5397520/)
- Tausczik, Y. R., & Pennebaker, J. W. (2010). The psychological meaning of words: LIWC and computerized text analysis methods. *Journal of Language and Social Psychology, 29*(1), 24–54.
- Settanni, M., Azucar, D., & Marengo, D. (2018). Predicting individual characteristics from digital traces on social media: A meta-analysis. *Cyberpsychology, Behavior, and Social Networking, 21*(4), 217–228. [Preprint](https://iris.unito.it/bitstream/2318/1774663/4/preprint%20Settanni%20et%20al%20meta%20analysis.pdf)
- Templeton, E. M., et al. (2022). Fast response times signal social connection in conversation. *PNAS, 119*(4). [Article](https://pmc.ncbi.nlm.nih.gov/articles/PMC8794835)
