"""Scripted content for the synthetic chat.db: people, facts and small talk.

Everything here is invented. Phone numbers use the reserved 555-01xx range
and emails use example.com. A "fact" is a short exchange that states
something checkable (a time, a place, an amount), paired with questions that
are worded differently from the exchange so retrieval cannot win on shared
keywords alone. The same fact templates are reused across contacts and
dates, so answering correctly needs the right *who* and *when*.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Person:
    key: str
    first: str
    last: str = ""
    phone: str | None = None  # as stored by Messages (E.164)
    email: str | None = None
    in_contacts: bool = True
    contact_phone_format: str | None = None  # how Contacts writes the number, if different
    organization: str | None = None  # org-only contact card

    @property
    def name(self) -> str:
        return self.organization or f"{self.first} {self.last}".strip()


PEOPLE: list[Person] = [
    Person("maya", "Maya", "Patel", "+15550100101", "maya.patel@example.com"),
    Person("jordan", "Jordan", "Lee", "+15550100102"),
    Person("sam", "Sam", "Rivera", "+15550100103", contact_phone_format="(555) 010-0103"),
    Person("priya", "Priya", "Nair", "+15550100104"),
    Person("diego", "Diego", "Alvarez", "+15550100105", contact_phone_format="555-010-0105"),
    Person("hannah", "Hannah", "Kim", None, "hannah.kim@example.com"),
    Person("linda", "Linda", "Brooks", "+15550100107"),
    Person("chris", "Chris", "Novak", "+15550100108"),
    Person("taylor", "Taylor", "Reed", "+15550100109", contact_phone_format="1 (555) 010-0109"),
    Person("noah", "Noah", "Fischer", "+15550100110"),
    Person("olivia", "Olivia", "Chen", "+15550100111"),
    Person("dental", "", "", "+15550100150", organization="Riverside Dental"),
    # Not in Contacts: these stay as raw handles after ingestion.
    Person("unknown1", "Unknown", "One", "+15550100177", in_contacts=False),
    Person("unknown2", "Unknown", "Two", None, "night.owl@example.com", in_contacts=False),
    Person("shortcode", "Short", "Code", "262966", in_contacts=False),
]

# (key, display name or None for an unnamed group, member keys)
GROUPS: list[tuple[str, str | None, list[str]]] = [
    ("roommates", "Roommates", ["jordan", "sam"]),
    ("brunch", None, ["maya", "priya", "hannah"]),
    ("family", "Family", ["linda", "noah", "unknown1"]),
    ("trip", "Trip Crew", ["diego", "taylor", "chris", "olivia"]),
]

# Relative chattiness of each direct conversation (threads over the whole period).
DIRECT_ACTIVITY: dict[str, int] = {
    "maya": 150, "jordan": 110, "sam": 80, "priya": 70, "diego": 60, "hannah": 55, "linda": 90,
    "chris": 35, "taylor": 40, "noah": 45, "olivia": 30, "dental": 6, "unknown1": 14,
    "unknown2": 8, "shortcode": 10,
}
GROUP_ACTIVITY: dict[str, int] = {"roommates": 120, "brunch": 60, "family": 80, "trip": 70}


@dataclass(frozen=True)
class Question:
    text: str  # may use {name}, {chat}, {when} and slot names
    answer: str  # template over slots; the gold answer
    must_include: tuple[str, ...]  # slot names whose values a correct answer must contain
    evidence: tuple[int, ...]  # indexes into the fact's lines that hold the answer


@dataclass(frozen=True)
class FactTemplate:
    key: str
    lines: tuple[tuple[str, str], ...]  # (speaker, text): "A" starts, "B" replies, "C" = third member
    questions: tuple[Question, ...]
    slots: dict[str, tuple[str, ...]] = field(default_factory=dict)
    a_is: str = "them"  # who speaker A is in a direct chat: "me" | "them"
    group_only: bool = False
    repeatable: bool = False  # can recur with the same contact (questions then need a date)


WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

FACTS: tuple[FactTemplate, ...] = (
    FactTemplate(
        "dinner_plan",
        (("A", "are you free {day}? thinking we finally do dinner"),
         ("B", "yes!! where"),
         ("A", "{place}? havent been in forever"),
         ("B", "ooh yes. {time}?"),
         ("A", "perfect, see you then")),
        (Question("Which restaurant did {name} and I settle on{when}?", "{place}", ("place",), (2,)),
         Question("What time were {name} and I meeting to eat{when}?", "{time}", ("time",), (3,))),
        {"day": WEEKDAYS,
         "place": ("Luigi's", "Golden Lotus", "Casa Verde", "The Copper Pot", "Sakura Garden",
                   "Blue Door Bistro", "Pho Saigon", "Olive & Vine", "Smoky Joe's", "Tandoori Flame",
                   "La Paloma", "Noodle Theory"),
         "time": ("6:15", "6:45", "7:00", "7:30", "7:45", "8:00", "8:15", "8:30")},
        a_is="me", repeatable=True,
    ),
    FactTemplate(
        "flight_arrival",
        (("A", "booked!! I land at {airport} on {day} at {time}"),
         ("B", "nice, which airline"),
         ("A", "{airline}, flight {flight}"),
         ("B", "ok ill come get you, text me when you have your bags")),
        (Question("When does {name}'s plane get in{when}?", "{time}", ("time",), (0,)),
         Question("What is the flight number for {name}'s trip{when}?", "{flight}", ("flight",), (2,)),
         Question("Which airport am I picking {name} up from{when}?", "{airport}", ("airport",), (0,))),
        {"day": WEEKDAYS,
         "airport": ("SFO", "Oakland", "JFK", "LaGuardia", "O'Hare", "Midway", "LAX", "Burbank",
                     "Logan", "Sea-Tac"),
         "time": ("6:05am", "9:40am", "11:20am", "1:55pm", "3:10pm", "4:35pm", "8:50pm", "10:15pm"),
         "airline": ("Delta", "United", "Alaska", "JetBlue", "Southwest", "American"),
         "flight": ("DL482", "UA1173", "AS339", "B6914", "WN2260", "AA75", "DL1908", "UA644",
                    "AS1207", "B6233")},
        repeatable=True,
    ),
    FactTemplate(
        "wifi_password",
        (("A", "whats the wifi at your place again"),
         ("B", "network is {ssid}"),
         ("B", "password is {password}"),
         ("A", "got it thx")),
        (Question("What wifi password did I give {name}?", "{password}", ("password",), (2,)),
         Question("What is my wifi network called, according to what I told {name}?", "{ssid}", ("ssid",), (1,))),
        {"ssid": ("PrettyFlyForAWifi", "TheLANBeforeTime", "Wu-Tang LAN", "Bill Wi the Science Fi",
                  "HideYoKidsHideYoWifi", "NachoWifi"),
         "password": ("pineapple42!", "correcthorse9", "tacotuesday88", "blueMoon2024", "kitkat-7731",
                      "ravioli_ravioli")},
    ),
    FactTemplate(
        "gate_code",
        (("A", "im outside, how do i get in"),
         ("B", "gate code is {code}, then take the stairs to {floor}"),
         ("A", "ok coming up")),
        (Question("What is the code for {name}'s gate?", "{code}", ("code",), (1,)),),
        {"code": ("4471", "9024", "1836", "7750", "3319", "6082", "5547", "2296"),
         "floor": ("the 2nd floor", "the 3rd floor", "the 4th floor", "the top floor")},
        a_is="me",
    ),
    FactTemplate(
        "birthday",
        (("A", "wait when is your birthday, i always forget"),
         ("B", "{month} {daynum}!! write it down this time"),
         ("A", "putting it in my calendar right now")),
        (Question("What date was {name} born on (month and day)?", "{month} {daynum}", ("month", "daynum"), (1,)),),
        {"month": ("january", "february", "march", "april", "may", "june", "july", "august",
                   "september", "october", "november", "december"),
         "daynum": ("3rd", "9th", "12th", "14th", "17th", "21st", "22nd", "26th", "28th")},
        a_is="me",
    ),
    FactTemplate(
        "new_address",
        (("A", "we finally moved!!"),
         ("B", "omg congrats, whats the new address so i can send something"),
         ("A", "{street}, apt {apt}"),
         ("B", "saved")),
        (Question("Where does {name} live now that they moved?", "{street}, apt {apt}", ("street",), (2,)),
         Question("What is {name}'s apartment number at the new place?", "{apt}", ("apt",), (2,))),
        {"street": ("418 Maple Street", "77 Harbor Road", "1290 Juniper Ave", "36 Larkspur Lane",
                    "902 Cedar Court", "55 Wexford Way", "2301 Alder Blvd", "640 Quince Street"),
         "apt": ("2B", "4C", "7A", "12", "305", "9D", "1F", "210")},
    ),
    FactTemplate(
        "money_owed",
        (("A", "hey you still owe me for the {thing}"),
         ("B", "oh shoot how much was it"),
         ("A", "${amount}"),
         ("B", "sending it now")),
        (Question("How much did I have to pay {name} back for the {thing}{when}?", "${amount}", ("amount",), (2,)),),
        {"thing": ("concert tickets", "groceries", "uber", "airbnb", "pizza", "parking", "birthday gift",
                   "utilities"),
         "amount": ("18", "23.50", "37", "42", "61.25", "85", "112", "140")},
        repeatable=True,
    ),
    FactTemplate(
        "movie_plan",
        (("A", "want to see {movie} this weekend?"),
         ("B", "yes ive been waiting for that one"),
         ("A", "theres a {time} showing at the {theater}"),
         ("B", "book it")),
        (Question("What film did {name} and I plan to watch{when}?", "{movie}", ("movie",), (0,)),
         Question("Which cinema were {name} and I going to{when}?", "{theater}", ("theater",), (2,))),
        {"movie": ("The Last Lighthouse", "Midnight in Marfa", "Paper Rockets", "Quiet Thunder",
                   "The Glass Orchard", "Seven Winters", "Neon Harvest", "Salt and Static"),
         "time": ("4:20", "5:10", "6:40", "7:15", "9:30"),
         "theater": ("Roxy", "Vista", "Grand Lake", "Alamo", "Parkway", "Castro")},
        a_is="me", repeatable=True,
    ),
    FactTemplate(
        "secret_ingredient",
        (("A", "ok your {dish} was unreal, what do you put in it"),
         ("B", "dont tell anyone but the trick is {ingredient}"),
         ("A", "no way"),
         ("B", "swear. just a little")),
        (Question("What is the special thing {name} adds to their {dish}?", "{ingredient}", ("ingredient",), (1,)),),
        {"dish": ("chili", "banana bread", "tomato sauce", "guacamole", "fried rice", "pancakes"),
         "ingredient": ("fish sauce", "espresso powder", "a spoon of miso", "smoked paprika",
                        "brown butter", "a splash of pickle juice")},
        a_is="me",
    ),
    FactTemplate(
        "job_offer",
        (("A", "I GOT THE JOB"),
         ("B", "WHAT. which one??"),
         ("A", "{company}!! {role}, starting {startmonth}"),
         ("B", "so proud of you, we are celebrating")),
        (Question("Which company hired {name}?", "{company}", ("company",), (2,)),
         Question("What month does {name} begin the new position?", "{startmonth}", ("startmonth",), (2,)),
         Question("What role did {name} get hired for?", "{role}", ("role",), (2,))),
        {"company": ("Northwind Labs", "Brightline Health", "Kestrel Robotics", "Juniper Bank",
                     "Tidewater Energy", "Lumen Atlas"),
         "role": ("data analyst", "product designer", "staff nurse", "software engineer",
                  "account manager", "research associate"),
         "startmonth": ("february", "april", "june", "august", "october", "january")},
    ),
    FactTemplate(
        "pet_name",
        (("A", "we got a {animal}!!!"),
         ("B", "STOP. name??"),
         ("A", "{petname}"),
         ("B", "that is the best name ive ever heard")),
        (Question("What did {name} call their new {animal}?", "{petname}", ("petname",), (2,)),),
        {"animal": ("puppy", "kitten", "rabbit", "parrot", "hamster", "gecko"),
         "petname": ("Biscuit", "Waffles", "Pickle", "Captain", "Mochi", "Dumpling")},
    ),
    FactTemplate(
        "appointment",
        (("A", "can you drive me to my {kind} appointment"),
         ("B", "sure when is it"),
         ("A", "{day} at {time}, with dr {doctor}"),
         ("B", "ok ill be there 20 min before")),
        (Question("Who is the doctor {name} is seeing for the {kind} visit?", "Dr. {doctor}", ("doctor",), (2,)),
         Question("What time is {name}'s {kind} appointment?", "{time}", ("time",), (2,))),
        {"kind": ("dentist", "eye", "physical therapy", "dermatology"),
         "day": WEEKDAYS,
         "time": ("8:30am", "9:15am", "10:45am", "1:30pm", "2:15pm", "3:45pm"),
         "doctor": ("Okafor", "Lindqvist", "Marchetti", "Yoon", "Abernathy", "Castellanos")},
    ),
    FactTemplate(
        "book_rec",
        (("A", "i need something to read on the plane"),
         ("B", "{book} by {author}. trust me"),
         ("A", "whats it about"),
         ("B", "{genre}, i finished it in two days")),
        (Question("What book did {name} tell me to read?", "{book}", ("book",), (1,)),
         Question("Who wrote the novel {name} suggested?", "{author}", ("author",), (1,))),
        {"book": ("The Salt Road", "A Map of Small Hours", "Hollow Season", "The Cartographer's Daughter",
                  "Wintering Ground", "Lanterns for the Lost"),
         "author": ("Ines Calloway", "Tobias Renner", "Mirela Voss", "Dane Okoro", "Freya Halloran",
                    "Lucian Abara"),
         "genre": ("a slow burn mystery", "sci fi but sad", "a family saga", "a heist story",
                   "historical fiction", "a ghost story")},
        a_is="me",
    ),
    FactTemplate(
        "car_repair",
        (("A", "car update: mechanic says its the {part}"),
         ("B", "ugh how much"),
         ("A", "${cost} with labor"),
         ("B", "thats brutal im sorry")),
        (Question("What part of {name}'s vehicle was broken?", "the {part}", ("part",), (0,)),
         Question("How much was {name} quoted to get the car fixed?", "${cost}", ("cost",), (2,))),
        {"part": ("alternator", "water pump", "transmission", "catalytic converter", "brake rotors",
                  "starter motor"),
         "cost": ("340", "615", "890", "1250", "1475", "2100")},
    ),
    FactTemplate(
        "apartment_rent",
        (("A", "found a place i love"),
         ("B", "tell me everything"),
         ("A", "{beds} bedroom in {hood}, ${rent} a month"),
         ("B", "thats actually not bad for there")),
        (Question("What is the monthly rent on the apartment {name} found?", "${rent}", ("rent",), (2,)),
         Question("Which neighborhood is the place {name} wants to rent in?", "{hood}", ("hood",), (2,))),
        {"beds": ("one", "two", "three"),
         "hood": ("Fairmount", "Eastlake", "the Mission", "Riverside", "Old Town", "Cedar Hill"),
         "rent": ("1450", "1825", "2100", "2390", "2750", "3100")},
    ),
    FactTemplate(
        "concert_tickets",
        (("A", "GOT THEM. {band}, {month} {daynum}"),
         ("B", "no way!! where"),
         ("A", "{venue}, doors at {time}"),
         ("B", "best day ever")),
        (Question("Which band are {name} and I going to see{when}?", "{band}", ("band",), (0,)),
         Question("What venue is the show {name} got tickets for{when}?", "{venue}", ("venue",), (2,))),
        {"band": ("The Paper Kites Club", "Violet Static", "Hollow Coves Revival", "Mango Season",
                  "Nightjar Parade", "Slow Pulp Orchestra"),
         "month": ("march", "may", "july", "september", "november"),
         "daynum": ("2nd", "8th", "15th", "19th", "23rd", "30th"),
         "venue": ("the Fillmore", "Red Rocks", "the Ryman", "Thalia Hall", "the Anthem", "Stubb's"),
         "time": ("6:30", "7:00", "7:30", "8:00")},
        repeatable=True,
    ),
    FactTemplate(
        "locker_combo",
        (("A", "can you grab my bag from the gym, locker {locker}"),
         ("B", "whats the combo"),
         ("A", "{combo}"),
         ("B", "on it")),
        (Question("What is the combination to {name}'s gym locker?", "{combo}", ("combo",), (2,)),
         Question("Which locker number is {name}'s at the gym?", "{locker}", ("locker",), (0,))),
        {"locker": ("14", "27", "52", "63", "88", "109"),
         "combo": ("12-34-06", "08-22-31", "17-03-29", "25-11-04", "33-19-07", "02-27-15")},
    ),
    FactTemplate(
        "study_group",
        (("A", "where are we meeting for {course}"),
         ("B", "{room} in the {building}, {time}"),
         ("A", "ok bringing snacks")),
        (Question("Which room is the {course} study session with {name} in?", "{room}", ("room",), (1,)),
         Question("What building is {name}'s {course} study group meeting in?", "{building}", ("building",), (1,))),
        {"course": ("stats", "accounting", "databases", "econ", "finance"),
         "room": ("room 214", "room 3B", "room 118", "room 402", "room 27"),
         "building": ("library", "business school", "student union", "science hall"),
         "time": ("4pm", "5:30", "6pm", "7:15")},
        a_is="me",
    ),
    FactTemplate(
        "allergy",
        (("A", "im cooking for everyone saturday, any food stuff i should know"),
         ("B", "just that im allergic to {allergen}"),
         ("A", "noted, none of that"),
         ("B", "you're the best")),
        (Question("What food can {name} not eat because of an allergy?", "{allergen}", ("allergen",), (1,)),),
        {"allergen": ("shellfish", "peanuts", "tree nuts", "sesame", "eggs", "kiwi")},
        a_is="me",
    ),
    FactTemplate(
        "plumber",
        (("A", "do you have a good {trade}? ours flaked"),
         ("B", "yes, {proname} is great"),
         ("B", "{prophone}"),
         ("A", "lifesaver")),
        (Question("What is the name of the {trade} {name} recommended?", "{proname}", ("proname",), (1,)),
         Question("What phone number did {name} give me for the {trade}?", "{prophone}", ("prophone",), (2,))),
        {"trade": ("plumber", "electrician", "handyman", "locksmith"),
         "proname": ("Rosalind", "Mr. Dubois", "Arlo", "Big Mike", "Oksana", "Teodoro"),
         "prophone": ("555-0142", "555-0167", "555-0118", "555-0193", "555-0125", "555-0181")},
        a_is="me",
    ),
    FactTemplate(
        "deadline",
        (("A", "when is the {assignment} due again"),
         ("B", "{duedate} at {time}"),
         ("A", "ok so i have time"),
         ("B", "you say that every time")),
        (Question("What is the due date for the {assignment} that {name} told me about?", "{duedate}", ("duedate",), (1,)),),
        {"assignment": ("capstone proposal", "group presentation", "tax paperwork", "lease renewal",
                        "scholarship essay", "lab report"),
         "duedate": ("the 4th", "the 11th", "the 16th", "the 20th", "the 25th", "the 29th"),
         "time": ("noon", "5pm", "midnight", "9am")},
        a_is="me",
    ),
    FactTemplate(
        "sold_item",
        (("A", "finally sold the {item}"),
         ("B", "how much did you get"),
         ("A", "${price}, cash"),
         ("B", "nice, drinks on you")),
        (Question("How much money did {name} get for selling the {item}?", "${price}", ("price",), (2,)),),
        {"item": ("bike", "couch", "guitar", "old laptop", "camera", "treadmill"),
         "price": ("90", "150", "275", "320", "480", "600")},
    ),
    # --- Group-chat facts -----------------------------------------------------
    FactTemplate(
        "trip_dates",
        (("A", "ok locking it in: {city}, {daterange}"),
         ("B", "im in"),
         ("C", "booking flights tonight"),
         ("A", "the house is ${share} each for the whole stay"),
         ("B", "sending my share now")),
        (Question("What are the dates of the {city} trip planned in {chat}?", "{daterange}", ("daterange",), (0,)),
         Question("How much does each person owe for the house on the {city} trip?", "${share}", ("share",), (3,))),
        {"city": ("Lisbon", "Austin", "Montreal", "Asheville", "Santa Fe", "Portland"),
         "daterange": ("june 12-16", "july 3-8", "august 21-25", "october 9-13", "march 14-18",
                       "may 23-27"),
         "share": ("180", "215", "260", "310", "345", "405")},
        group_only=True,
    ),
    FactTemplate(
        "chores",
        (("A", "new rotation since nobody remembers: {chore} is on {chore_day}s"),
         ("B", "fine but im not doing it twice in a row"),
         ("C", "who has it this week"),
         ("A", "you do lol")),
        (Question("Which day of the week is {chore} scheduled for in {chat}?", "{chore_day}", ("chore_day",), (0,)),),
        {"chore": ("trash", "recycling", "bathroom cleaning", "kitchen deep clean"),
         "chore_day": ("monday", "tuesday", "wednesday", "thursday", "sunday")},
        group_only=True,
    ),
    FactTemplate(
        "gift_plan",
        (("A", "what are we getting {recipient} for the big day"),
         ("B", "i vote {gift}"),
         ("C", "yes. ${budget} each?"),
         ("A", "done, ill order it")),
        (Question("What present did {chat} decide to buy for {recipient}?", "{gift}", ("gift",), (1,)),
         Question("How much is each person chipping in for {recipient}'s gift in {chat}?", "${budget}", ("budget",), (2,))),
        {"recipient": ("grandma", "coach", "the landlord", "aunt Rosa", "uncle Pete"),
         "gift": ("a record player", "a pasta maker", "a weekend spa pass", "a telescope",
                  "a framed map", "an espresso machine"),
         "budget": ("15", "25", "30", "40", "50", "65")},
        group_only=True,
    ),
    FactTemplate(
        "meetup_spot",
        (("A", "where should we all meet saturday"),
         ("B", "{spot}, {time}"),
         ("C", "works"),
         ("A", "dont be late this time")),
        (Question("Where did {chat} agree to meet up{when}?", "{spot}", ("spot",), (1,)),),
        {"spot": ("the north entrance of the park", "the fountain by the library", "Dock 4",
                  "the coffee cart on 9th", "the trailhead lot", "the east ticket gate"),
         "time": ("10am", "11:30", "noon", "2pm", "4:30")},
        group_only=True, repeatable=True,
    ),
)

# fact key -> (slot, line index) of a distinctive term. Each becomes an exact-term lookup
# question such as: Which chat was it where "Luigi's" came up? That is the kind of query
# keyword search exists for, so the eval set does not only reward semantic matching.
KEYWORD_TERMS: dict[str, tuple[str, int]] = {
    "dinner_plan": ("place", 2), "flight_arrival": ("flight", 2), "wifi_password": ("password", 2),
    "gate_code": ("code", 1), "new_address": ("street", 2), "movie_plan": ("movie", 0),
    "secret_ingredient": ("ingredient", 1), "job_offer": ("company", 2), "pet_name": ("petname", 2),
    "appointment": ("doctor", 2), "book_rec": ("book", 1), "car_repair": ("part", 0),
    "apartment_rent": ("hood", 2), "concert_tickets": ("band", 0), "locker_combo": ("combo", 2),
    "study_group": ("room", 1), "plumber": ("prophone", 2), "trip_dates": ("city", 0),
    "gift_plan": ("gift", 1), "meetup_spot": ("spot", 1),
}

# Templates deliberately never used for certain people, so "what is X allergic
# to?" has no answer for them: the system should say so rather than guess.
UNANSWERABLE_TEMPLATES = ("allergy", "pet_name", "job_offer", "gate_code", "locker_combo",
                          "birthday", "car_repair", "apartment_rent")

# --- Small talk -------------------------------------------------------------
# Short exchanges with no checkable fact. Several touch the same topics as the
# facts (food, flights, movies, money) so they act as retrieval distractors.
FILLER_THREADS: tuple[tuple[tuple[str, str], ...], ...] = (
    (("A", "you up?"), ("B", "barely"), ("A", "same")),
    (("A", "how was your day"), ("B", "long. so long"), ("A", "want to call later?"), ("B", "yes please")),
    (("A", "did you see the game last night"), ("B", "dont even talk to me about it"), ("A", "lol")),
    (("A", "im so hungry"), ("B", "when are you not"), ("A", "fair")),
    (("A", "ugh my flight got delayed again"), ("B", "nooo how long"), ("A", "no idea, they keep changing it")),
    (("A", "that restaurant last week was so good"), ("B", "i still think about the bread"), ("A", "THE BREAD")),
    (("A", "running late sorry"), ("B", "no worries, im not even there yet")),
    (("A", "can you send me that photo"), ("B", "which one"), ("A", "the one from the beach"), ("B", "sent")),
    (("A", "happy friday!!"), ("B", "we made it")),
    (("A", "i cant sleep"), ("B", "put the phone down"), ("A", "you first")),
    (("A", "do we need anything from the store"), ("B", "milk and maybe eggs"), ("A", "ok")),
    (("A", "the wifi is being so slow today"), ("B", "did you restart the router"), ("A", "twice")),
    (("A", "movie night soon?"), ("B", "yes, your pick this time"), ("A", "dangerous")),
    (("A", "i think i left my charger at yours"), ("B", "its on the counter, ill bring it")),
    (("A", "how much was the bill"), ("B", "dont worry about it, you got the last one")),
    (("A", "good luck today!!"), ("B", "thank you i am so nervous"), ("A", "you will crush it")),
    (("A", "are you watching this"), ("B", "the finale?? yes"), ("A", "no spoilers im ten min behind")),
    (("A", "the traffic is unreal"), ("B", "take the bridge"), ("A", "too late")),
    (("A", "coffee tomorrow?"), ("B", "cant, swamped at work"), ("A", "next week then")),
    (("A", "i just saw the funniest dog"), ("B", "pics or it didnt happen"), ("A", "it ran away too fast")),
    (("A", "remind me to call the dentist"), ("B", "call the dentist"), ("A", "very helpful thank you")),
    (("A", "home safe"), ("B", "good. night!")),
    (("A", "are you coming tonight"), ("B", "wouldnt miss it")),
    (("A", "that meeting could have been an email"), ("B", "every single time")),
    (("A", "its so cold today"), ("B", "i refuse to go outside"), ("A", "same honestly")),
    (("A", "thinking about getting a dog"), ("B", "you say that every month"), ("A", "this time i mean it")),
    (("A", "rent is due friday right"), ("B", "yep, same as always")),
    (("A", "did you finish the book yet"), ("B", "three chapters left, no spoilers")),
    (("A", "my car is making that noise again"), ("B", "you really need to get that looked at")),
    (("A", "we should plan a trip"), ("B", "we say this every year"), ("A", "this is the year")),
    (("A", "what time is it there"), ("B", "almost midnight"), ("A", "go to bed!!")),
    (("A", "lunch?"), ("B", "already ate sorry"), ("A", "traitor")),
    (("A", "just landed"), ("B", "welcome back!!")),
    (("A", "i owe you one"), ("B", "you owe me several")),
    (("A", "this weather is perfect"), ("B", "park later?"), ("A", "yes")),
    (("A", "did you get my email"), ("B", "reading it now")),
)

FILLER_SINGLES: tuple[str, ...] = (
    "lol", "omg", "haha", "ok sounds good", "on my way", "be there in 10", "love you", "miss you",
    "call me when you can", "thinking of you", "good morning", "goodnight", "thank you!!", "no problem",
    "wait what", "seriously??", "that is wild", "ok bye", "brb", "one sec",
)

# Automated messages for the short-code sender.
SHORTCODE_LINES: tuple[str, ...] = (
    "Your verification code is {code}. It expires in 10 minutes.",
    "Your package is out for delivery today.",
    "Reminder: your appointment is tomorrow. Reply C to confirm.",
    "Your one-time passcode is {code}. Do not share it.",
)

DENTAL_LINES: tuple[str, ...] = (
    "Riverside Dental: this is a reminder of your cleaning next week. Reply YES to confirm.",
    "Riverside Dental: thank you for your visit. How did we do?",
)
