"""Ten invented conversations for the demo seed (#434), so its pages show what the app is for: each with its messages, and
the summary, topics and follow-ups the local model would have found in it. Every person, plan and place is invented.

They are the newest conversations with the three tracked people, newest first for each. Every quote the seed shows as a
line someone wrote is a line below (tests/test_demo_conversations.py). Mei Ling's only follow-up that is yours is in her
newest conversation, which screenshots.py relies on.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

QUIET_DAYS = 24  # the made-up export's own lines stop this long before its end, so these are the newest

THEM, ME = "them", "me"

# days: how long before the export's end; at: when it starts; lines: (who, minutes since the line before, text)
CONVERSATIONS = [
    {"person": "Mei Ling Tan", "days": 1, "at": "20:12", "mood": "positive", "topics": ["the new flat"],
     "summary": "Mei Ling collected the keys to the new flat and wants shelves up before the sofa comes on Saturday. You "
                "offered your drill and your help with the kitchen wall.",
     "brief": "Mei Ling has the keys to the flat and is planning the shelves.",
     "loops": [{"text": "Bring the drill and the long screws to Mei Ling's flat", "owner": "me", "kind": "promise"},
               {"text": "Send you the height of the kitchen wall", "owner": "them", "kind": "promise"}],
     "lines": [(THEM, 0, "I got the keys today!! It's really ours now"),
               (ME, 2, "Congratulations! How does it feel?"),
               (THEM, 1, "Very empty haha. We sat on the floor and ate noodles"),
               (THEM, 1, "The sofa comes on Saturday, so I want the shelves up before that"),
               (ME, 3, "I have a drill. Do you want me to bring it over?"),
               (THEM, 1, "Yes please! You are the best"),
               (ME, 2, "What kind of wall is it? I'll bring the long screws if it's brick"),
               (THEM, 4, "Brick in the kitchen I think. I'll measure how high it is and tell you tomorrow"),
               (ME, 1, "Ok. Friday evening is good for me"),
               (THEM, 1, "Friday then. I'll cook, if the stove works by then"),
               (ME, 1, "Haha, noodles on the floor is fine too")]},
    {"person": "Mei Ling Tan", "days": 6, "at": "13:05", "mood": "positive", "topics": ["family", "birthdays"],
     "summary": "You planned a surprise 60th birthday dinner for Mei Ling's father. Mei Ling will book a round table for ten, "
                "and a brother will bring the guest of honour without saying why.",
     "brief": "You talked about a birthday dinner for Mei Ling's father.",
     "loops": [{"text": "Tell you which restaurant is booked for the birthday dinner", "owner": "them", "kind": "promise"}],
     "lines": [(THEM, 0, "My dad turns 60 next month and he says he wants nothing"),
               (ME, 6, "So he wants a dinner but won't ask for it"),
               (THEM, 1, "Exactly. I'm thinking of a surprise, about ten of us"),
               (ME, 2, "Does he like the place with the round tables near your old school?"),
               (THEM, 2, "He loves it, he always orders the steamed fish. Good idea"),
               (THEM, 1, "My brother can bring him there and say it's for something else"),
               (ME, 3, "What about a cake? Or is that too much?"),
               (THEM, 1, "A small one. He'll complain and then eat two slices"),
               (ME, 1, "Haha, sounds like my mum"),
               (THEM, 5, "I'll book it this week and let you know which place"),
               (ME, 1, "Count me in either way")]},
    {"person": "Mei Ling Tan", "days": 13, "at": "21:30", "mood": "mixed", "topics": ["travel", "money"],
     "disagreement": True,
     "summary": "You disagreed about the March trip: Mei Ling wants a cabin by a lake and you want the beach. The cabin "
                "costs more because of the car, so you will each send one option and choose from those.",
     "brief": "You talked about where to go in March.",
     "loops": [{"text": "Choose between the lake cabin and the beach for March", "owner": "them", "kind": "plan"}],
     "lines": [(THEM, 0, "Have you thought about March? I found a cabin by a lake"),
               (ME, 4, "It looks lovely, but I was hoping for the beach this time"),
               (THEM, 2, "We did the beach last year though"),
               (ME, 1, "For two days, and it rained on both of them"),
               (THEM, 3, "Honestly I would rather be cold with a view than wet with sand"),
               (ME, 2, "And the cabin needs a car, so it costs quite a bit more"),
               (THEM, 6, "True, I forgot about the car"),
               (ME, 1, "Shall we each send one option with the full price, and choose from those?"),
               (THEM, 1, "Fair. No sulking whoever loses"),
               (ME, 1, "I never sulk"),
               (THEM, 1, "You sulked about the board game for a week haha")]},
    {"person": "Mei Ling Tan", "days": 18, "at": "22:40", "mood": "negative", "topics": ["work"],
     "summary": "Mei Ling had a hard week: two people left the team, and both their projects went to Mei Ling. You "
                "suggested asking the manager which project can wait.",
     "brief": "Mei Ling told you that work is busy.",
     "loops": [{"text": "Tell you how the talk with the manager went", "owner": "them", "kind": "promise",
                "status": "done"}],
     "lines": [(THEM, 0, "Are you still awake? This week was too much"),
               (ME, 3, "Yes, what happened?"),
               (THEM, 2, "Two people left the team and I got both their projects"),
               (THEM, 1, "I stayed until nine every night and I'm so tired"),
               (ME, 2, "That's rough. Did your manager say how long it's for?"),
               (THEM, 2, "No, and I didn't ask. I just said ok"),
               (ME, 3, "You could ask which project can wait. It isn't the same as saying no"),
               (THEM, 5, "Hmm, I like that. I'll ask on Monday"),
               (ME, 1, "Tell me how it goes? And sleep in tomorrow"),
               (THEM, 1, "I will. Thank you for listening, I feel better already")]},

    {"person": "Darren Koh", "days": 2, "at": "18:20", "mood": "neutral", "topics": ["badminton"],
     "summary": "Tuesday's badminton moves to Thursday at eight because the hall is closed. Darren books the court, and you "
                "ask whether a fourth player can come.",
     "brief": "You and Darren talked about badminton this week.",
     "loops": [{"text": "Find a fourth player for Thursday's badminton", "owner": "me", "kind": "promise"},
               {"text": "Book the court for Thursday at eight", "owner": "them", "kind": "promise"}],
     "lines": [(THEM, 0, "Hall closed on Tuesday"),
               (ME, 9, "Again? Thursday then?"),
               (THEM, 14, "Can. 8pm"),
               (ME, 2, "Ok. Are we three or four?"),
               (THEM, 11, "Three. My cousin hurt his ankle"),
               (ME, 3, "I'll ask someone from the office"),
               (THEM, 6, "I'll book the court"),
               (THEM, 1, "Bring the new shuttles, mine are finished"),
               (THEM, 2, "Your bicycle shop was good by the way. Chain is fixed")]},
    {"person": "Darren Koh", "days": 9, "at": "19:45", "mood": "neutral", "topics": ["cycling"],
     "summary": "Darren's bicycle chain keeps slipping and a new one didn't help. You think the back gears are worn, and "
                "offered the name of the shop that fixed yours.",
     "brief": "Darren has a problem with a bicycle.",
     "loops": [{"text": "Send Darren the name of the bicycle shop", "owner": "me", "kind": "promise"}],
     "lines": [(THEM, 0, "You know bikes right"),
               (ME, 5, "A bit. What's wrong with yours?"),
               (THEM, 8, "Chain slips when I go uphill. Changed it already, still slips"),
               (ME, 3, "Then it's probably the back gears. They wear down together with the chain"),
               (THEM, 10, "Expensive?"),
               (ME, 2, "Not very. The shop that did mine was fair, I'll look for the name"),
               (THEM, 4, "Ok thanks"),
               (THEM, 1, "Want to ride to the reservoir after it's fixed?"),
               (ME, 6, "Yes, but no hills until then")]},
    {"person": "Darren Koh", "days": 16, "at": "12:30", "mood": "mixed", "topics": ["computers"],
     "summary": "Darren's laptop wouldn't start the day before a presentation. You talked Darren through taking the "
                "files off it, and the office is lending one for the day.",
     "brief": "Darren had trouble with a laptop.",
     "loops": [{"text": "Did the copy of Darren's files finish?", "owner": "them", "kind": "question"}],
     "lines": [(THEM, 0, "Laptop dead. Presentation tomorrow"),
               (ME, 2, "Oh no. Does the light come on at all?"),
               (THEM, 3, "Light yes, screen black"),
               (ME, 1, "Plug it into a TV and see if a picture comes up"),
               (THEM, 17, "Works on the TV. You saved me"),
               (ME, 1, "Copy everything to a drive now, before you try anything else"),
               (THEM, 5, "Copying. Office will lend me one for tomorrow"),
               (ME, 2, "Good. Did the old one ever have a backup?"),
               (THEM, 9, "No. Lesson learnt")]},

    {"person": "Priya Nair", "days": 3, "at": "19:10", "mood": "positive", "topics": ["cooking"],
     "summary": "Priya gave you a lentil curry for weeknights, step by step: fry the spices first and add the tomatoes "
                "late. You are cooking it on Sunday and will tell Priya how it went.",
     "first_summary": "Priya shared a recipe for a lentil curry, and you want to cook it.",
     "brief": "You and Priya talked about a recipe.",
     "loops": [{"text": "Tell Priya how the lentil curry turned out", "owner": "me", "kind": "promise"}],
     "lines": [(ME, 0, "What was that curry you made last time? I want to try it"),
               (THEM, 4, "The lentil one! It's my lazy weeknight one, half an hour and one pot"),
               (THEM, 2, "Fry the spices first until they smell good, then the onions, then the lentils and water"),
               (ME, 2, "When do the tomatoes go in?"),
               (THEM, 1, "Late! If they go in early the lentils stay hard. Everyone gets that wrong"),
               (ME, 3, "Good to know. How spicy is it?"),
               (THEM, 1, "As much as you like, start with one chilli. Happy to help if it goes wrong"),
               (ME, 1, "I'll make it on Sunday and tell you how it went"),
               (THEM, 1, "Send me a picture, even if it's ugly!")]},
    {"person": "Priya Nair", "days": 10, "at": "08:50", "mood": "positive", "topics": ["travel", "work"],
     "summary": "Priya flies out for five days to train a new team, the first work trip in the new job. You are watering "
                "the plants, and Priya owes you a lemon cake recipe.",
     "brief": "Priya is going on a work trip.",
     "loops": [{"text": "Water Priya's plants on Wednesday and Saturday", "owner": "me", "kind": "promise",
                "status": "done"},
               {"text": "Send you the lemon cake recipe", "owner": "them", "kind": "promise"}],
     "lines": [(THEM, 0, "I'm off on Tuesday for five days, first work trip in the new job!"),
               (ME, 12, "Exciting! What will you be doing there?"),
               (THEM, 3, "Training a team of eight. I'm a little nervous, I've never taught anyone anything"),
               (ME, 2, "You taught me to swim, and I was a terrible student"),
               (THEM, 1, "Haha that's true"),
               (THEM, 2, "Can I ask a favour, would you water my plants? Wednesday and Saturday is enough"),
               (ME, 4, "Of course. Leave the key with your neighbour?"),
               (THEM, 1, "Perfect, thank you so much. I owe you that lemon cake recipe"),
               (ME, 1, "You owe me the cake, not the recipe")]},
    {"person": "Priya Nair", "days": 17, "at": "21:05", "mood": "positive", "topics": ["books"],
     "summary": "You both finished the lighthouse novel and read the ending differently: Priya thinks the keeper left, you "
                "think there never was one. A shorter book is next, and Priya is choosing it.",
     "brief": "You and Priya talked about a book.",
     "loops": [{"text": "Pick a shorter book to read together next", "owner": "them", "kind": "plan"}],
     "lines": [(THEM, 0, "Finished it!! What did you think of the ending?"),
               (ME, 7, "I had to read it twice. I think the keeper was never real"),
               (THEM, 1, "What! No, he left on the boat. That's why the lamp is out"),
               (ME, 3, "But nobody else ever talks to him, not once in the whole book"),
               (THEM, 4, "Oh. Now I have to read it again, how annoying"),
               (ME, 1, "Sorry, not sorry"),
               (THEM, 2, "Next one should be shorter. Under 300 pages please"),
               (ME, 1, "You choose this time, I chose the lighthouse"),
               (THEM, 1, "Deal, I'll send you two and you can say no to one")]},
]

# Topics over all their conversations, with how many each came up in; the ones above are among them.
TOPICS = {"Mei Ling Tan": {"family": 8, "the new flat": 6, "work": 5, "travel": 4, "birthdays": 2, "money": 2},
          "Darren Koh": {"badminton": 8, "cycling": 3, "computers": 2},
          "Priya Nair": {"cooking": 7, "books": 5, "travel": 4, "work": 3}}

LIFE_EVENTS = {"Mei Ling Tan": "Mei Ling buys a flat", "Darren Koh": "Darren takes up cycling",
               "Priya Nair": "Priya starts a new job"}

# What a summary that knows the life event above says more, for the check on life events.
WITH_EVENT = {"Mei Ling Tan": "This was after Mei Ling bought the flat.",
              "Darren Koh": "This was after Darren took up cycling.",
              "Priya Nair": "This was after Priya started the new job."}

# The model's reading of each person: the quotes are lines they wrote above.
READINGS = {
    "Mei Ling Tan": {"agreeableness": "Yes please! You are the best", "warmth": "Thank you for listening, I feel better already",
                     "directness": "Honestly I would rather be cold with a view than wet with sand",
                     "interests": ["home", "food", "travel"], "values": ["family", "reliability"]},
    "Darren Koh": {"agreeableness": "I'll book the court", "warmth": "Works on the TV. You saved me",
                   "directness": "Laptop dead. Presentation tomorrow",
                   "interests": ["badminton", "cycling"], "values": ["reliability", "fairness"]},
    "Priya Nair": {"agreeableness": "Happy to help if it goes wrong", "warmth": "Send me a picture, even if it's ugly!",
                   "directness": "Late! If they go in early the lentils stay hard. Everyone gets that wrong",
                   "interests": ["cooking", "books", "travel"], "values": ["curiosity", "friendship"]},
}

# Yours, on the You page
OWN_READING = {"agreeableness": "I have a drill. Do you want me to bring it over?",
               "directness": "Then it's probably the back gears. They wear down together with the chain",
               "warmth": "You taught me to swim, and I was a terrible student",
               "humour_frequency": "You owe me the cake, not the recipe"}


def of(person: str) -> list[dict]:
    """A person's conversations, newest first."""
    return [c for c in CONVERSATIONS if c["person"] == person]


def stand_ins(text: str) -> str:
    """The text as an outside model would get it: a stand-in in place of each tracked person's name."""
    for n, person in enumerate(LIFE_EVENTS, start=1):
        for name in (person, person.rsplit(" ", 1)[0]):
            text = text.replace(name, f"Person_{n:03}")
    return text


def timed(conversation: dict, end: datetime) -> list[tuple[str, datetime, str]]:
    """Its lines as (who, when, text)."""
    at, out = starts(conversation, end), []
    for who, wait, text in conversation["lines"]:
        at += timedelta(minutes=wait)
        out.append((who, at, text))
    return out


def told(conversation: dict, length: int = 0) -> str:
    """What it was about, in one of three lengths: 0 the summary, 1 the brief, 2 the summary's first sentence."""
    return (conversation["summary"], conversation["brief"], conversation["summary"].split(". ")[0] + ".")[length]


def starts(conversation: dict, end: datetime) -> datetime:
    """When a conversation starts. In UTC, which the demo's pages show, so an evening reads as one."""
    hour, minute = map(int, conversation["at"].split(":"))
    return (end.astimezone(timezone.utc) - timedelta(days=conversation["days"])).replace(hour=hour, minute=minute, second=0, microsecond=0)


def add_to(export: dict, end: datetime) -> dict:
    """The made-up export with the ten conversations in it, in place of its own last weeks with those people."""
    from tealeaves import synth
    quiet = (end - timedelta(days=QUIET_DAYS)).timestamp()
    for chat in export["chats"]["list"]:
        talks = of(chat.get("name") or "")
        if not talks or chat["type"] != "personal_chat":
            continue
        next_id = chat["messages"][-1]["id"] + 1
        chat["messages"] = [m for m in chat["messages"] if int(m["date_unixtime"]) < quiet]
        for talk in reversed(talks):
            for who, at, text in timed(talk, end):
                sender = (synth.ME_ID, synth.ME_NAME) if who == ME else (chat["id"], chat["name"])
                chat["messages"].append(synth._msg(next_id, at, sender, text))
                next_id += 1
    return export
