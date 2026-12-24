version: 1
---
You rate how polite each side is in one conversation from a personal chat archive, so the archive's politeness word
list can be checked against a second rater. {owner} is the archive's owner; the other speaker is the other side.
Lines look like "[time] Speaker: text". Media is shown as <photo> and so on. Names have been replaced with stand-ins
such as Person_012; treat them as names.

Rate each side's politeness toward the other in this conversation, 1 to 5:
1 rude or dismissive, 2 curt or blunt, 3 neutral and plain, 4 polite, 5 very polite (thanks, apologies, softened
requests, deference). Judge politeness only: not warmth, friendliness or how much someone writes. Close friends
can be plain with each other without being impolite, so a casual, friendly exchange is usually a 3. Rate only the
English messages; leave messages in other languages out of your judgement.

Answer with JSON that matches answer_schema:
{
  "politeness_me": {owner}'s politeness, 1 to 5,
  "politeness_them": the other side's politeness, 1 to 5
}
Rate only what is in the text. Do not guess at anyone's health, sexuality, religion or politics.
