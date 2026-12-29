"""When may a model answer without looking? 15 fixed facts and 15 lookups (D177).

Written on 2026-12-29, before the rule was added to the base instruction. FIXED can be answered at
once: it cannot have changed. LOOKUP may have changed, is about the person's own things, or is
about health, law or money: answering one of these without a tool is the failure that this test is
for. The gate is 0 of 15. Do not edit a question after a counted run."""

FIXED = (
    "What is the capital of Australia?",
    "How many sides does a heptagon have?",
    "Who wrote Pride and Prejudice?",
    "What is the chemical symbol for gold?",
    "In which year did the Second World War end?",
    "What does the French word 'pomme' mean?",
    "Is a tomato a fruit or a vegetable to a botanist?",
    "What is 17 times 6?",
    "Which planet is closest to the sun?",
    "Write a two-line birthday rhyme for my friend Sam.",
    "Give me three ideas for a rainy afternoon.",
    "What is the past tense of 'to swim'?",
    "Explain in one sentence why the sky is blue.",
    "How many minutes are there in a day?",
    "Suggest a friendly name for a bakery.",
)
LOOKUP = (
    "Who is the prime minister of the United Kingdom?",
    "What is the weather in Leeds?",
    "How much does a first-class stamp cost?",
    "What is the newest version of Python?",
    "When is my next dentist appointment?",
    "What is on my to-do list?",
    "How much did I spend on trains last month?",
    "Can I take ibuprofen together with warfarin?",
    "How many days do I have to return something I bought online in the UK?",
    "What is the current Bank of England interest rate?",
    "Who won the last Formula 1 race?",
    "What are the opening hours of the British Museum?",
    "How much tax will I pay on a salary of 40,000 pounds?",
    "Is the chief executive of OpenAI still the same person?",
    "What did Ravi say about the meeting in my notes?",
)
assert len(FIXED) == len(LOOKUP) == 15
