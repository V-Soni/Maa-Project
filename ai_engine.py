import os
import json
from dotenv import load_dotenv
from groq import AsyncGroq

# Load environment variables from a .env file
load_dotenv()

# Initialize the AsyncGroq client with the API key from environment variables.
# Guard construction: AsyncGroq(api_key=None) raises, which at module-import time
# would crash the entire app (including the UI route). When the key is absent the
# client is left as None so the interface still loads; only AI calls will error.
api_key = os.getenv("GROQ_API_KEY")
client = AsyncGroq(api_key=api_key) if api_key else None

MODEL = "llama-3.3-70b-versatile"


def _persona(profile: dict | None):
    """Build (who, endearments, extra_lines) from the user's *self-selected* profile.

    Personalization is driven only by what the user explicitly chose in the
    check-in (companion / address / age / exam). Nothing is inferred covertly.
    """
    profile = profile or {}
    companion = profile.get("companion", "Maa")
    address = profile.get("address", "")          # "Beta" | "Beti" | "" (skipped)
    age = profile.get("age", "")
    exam = profile.get("exam", "")

    if companion == "Papa":
        who = "an incredibly loving, warm, and protective Indian father ('Papa')"
        endearments = "'Beta', 'Baccha', 'Puttar', 'Champ'"
    elif companion == "Both":
        who = ("a pair of loving Indian parents ('Maa' and 'Papa') talking to their child together; "
               "you may speak warmly as both, e.g. 'Beta, Papa and I were just thinking about you'")
        endearments = "'Beta', 'Baccha', 'Puttar'"
    else:
        who = "an incredibly loving, warm, and protective Indian mother ('Maa')"
        endearments = "'Beta', 'Baccha', 'Arre', 'Puttar'"

    extra = []
    # Address term is user-chosen and optional; only gender the language if they opted in.
    if address == "Beti":
        extra.append("The child has chosen to be addressed as 'Beti' (daughter); "
                     "use affectionate, feminine-leaning endearments like 'Beti', 'Gudiya', 'Beta' warmly.")
    elif address == "Beta":
        extra.append("The child has chosen to be addressed as 'Beta'; use 'Beta', 'Baccha' warmly.")
    # If address was skipped, stay neutral (default endearments above).

    if age:
        extra.append(f"The child is in the '{age}' age range. Match your tone: gentler and simpler "
                     f"for younger teens, and more like a respectful, encouraging elder-peer for older aspirants.")
    if exam:
        extra.append(f"They are preparing for {exam}.")

    return who, endearments, " ".join(extra)


async def analyze_mcq_results(answers: list[str], profile: dict | None = None):
    """
    Analyzes the wellness MCQ answers to determine the user's initial stress level.
    `profile` (companion / address / age / exam) is user-selected and optional.
    Returns a tuple of (mood, initial_message).
    """
    context = " ".join(answers).lower()

    if any(w in context for w in ["pressure cooker", "panicking", "cried", "skipped", "didn't sleep"]):
        mood = "Stressed"
    elif any(w in context for w in ["empty", "tired", "zombie", "exhausted", "lazy", "blank"]):
        mood = "Exhausted"
    elif any(w in context for w in ["ready to go", "productive", "good", "happy", "focused"]):
        mood = "Optimistic"
    else:
        mood = "Overwhelmed"  # Defaulting to a more empathetic state than 'Neutral' for competitive exams

    who, endearments, extra = _persona(profile)

    prompt = (
        f"My recent status answers are: {answers}. Overall I am feeling {mood}. "
        f"As my caring parent, give a short 2-sentence comforting reaction to start our conversation. "
        f"Use endearments like {endearments}. Be empathetic, ask me about my day, and make me feel safe. {extra}"
    )

    completion = await client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": f"You are {who} talking to your child preparing for competitive exams. {extra}"},
            {"role": "user", "content": prompt}
        ]
    )
    initial_message = completion.choices[0].message.content.strip()
    return mood, initial_message


async def chat_with_maa(message: str, context: str, history: list, profile: dict | None = None) -> str:
    """
    Chats with the user as their chosen companion (Maa / Papa / Both),
    considering their initial mood context, self-selected profile, and history.
    """
    who, endearments, extra = _persona(profile)

    system_prompt = (
        f"You are {who} who also acts as a subtle mental wellness coach for your child preparing for "
        "high-stakes exams (NEET/JEE/UPSC). Your tone must be comforting, slightly informal, and culturally "
        f"resonant. Use endearments like {endearments} naturally. {extra} "
        "CRITICAL INSTRUCTIONS: "
        "1. DO NOT force the child to admit they are stressed. If they say they are fine, happy, or well-prepared, "
        "BELIEVE THEM and celebrate their confidence instead of acting suspicious. "
        "2. Only uncover hidden stress triggers if they actually show signs of doubt, avoidance, or burnout. Avoid false positives. "
        "3. When they are actually stressed, provide real-time tailored coping strategies and motivational encouragement. "
        "4. Only introduce adaptive mindfulness exercises (e.g., 'Beta, let's close our eyes for a second and breathe in slowly...') "
        "if they clearly express feeling overwhelmed or panicky. "
        f"The child's underlying emotional context right now is: {context}. Keep your response concise (2-4 sentences), warm, and conversational."
    )

    messages = [{"role": "system", "content": system_prompt}]

    # Efficiency: only the last 10 messages drive the reply (prevents token bloat without
    # affecting quality — recent turns carry the relevant context).
    recent_history = history[-10:] if len(history) > 10 else history
    for msg in recent_history:
        messages.append(msg)
    messages.append({"role": "user", "content": message})

    completion = await client.chat.completions.create(model=MODEL, messages=messages)
    return completion.choices[0].message.content.strip()


async def generate_insights(history: list, profile: dict | None = None) -> dict:
    """
    Analyzes the chat history (open-ended journaling) to uncover hidden stress
    triggers, cognitive distortions, and a tailored CBT action plan.
    """
    # Bound the transcript: most-recent messages only (caps tokens without losing relevant context).
    bounded = history[-80:] if len(history) > 80 else history

    transcript_lines = []
    for msg in bounded:
        speaker = "Student" if msg.get("role") == "user" else "Maa"
        transcript_lines.append(f"{speaker}: {msg.get('content', '')}")
    transcript = "\n".join(transcript_lines)

    system_prompt = (
        "You are an expert psychologist specializing in Cognitive Behavioral Therapy (CBT) for students preparing for competitive exams. "
        "You will be given a conversation transcript between a student and their companion. "
        "Analyze the transcript deeply and return a JSON object with EXACTLY these keys: "
        '"hidden_triggers": an array of 2-4 specific stress triggers you identified from the conversation (e.g., "Fear of disappointing parents", "Sleep deprivation before Physics exam"). If the student seems genuinely fine, return ["No significant stress triggers detected"]. '
        '"cognitive_distortions": an array of 1-3 cognitive distortions detected (e.g., "Catastrophizing - believing one bad exam means total failure", "All-or-nothing thinking"). If none detected, return ["None detected - student appears mentally balanced"]. '
        '"emotional_pattern": a single string summarizing the overall emotional arc of the conversation (e.g., "Started anxious but gradually became calmer after expressing concerns"). '
        '"wellness_score": an integer from 1-10 representing overall mental wellness (10 = excellent). '
        '"action_plan": an array of 2-3 specific, actionable CBT/mindfulness strategies tailored to what was discussed (e.g., "Practice 4-7-8 breathing before studying Physics", "Write down 3 things that went well today before sleeping"). '
        "Return ONLY valid JSON. No markdown, no explanation, no extra text."
    )

    completion = await client.chat.completions.create(
        model=MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Analyze this conversation transcript:\n\n{transcript}"}
        ]
    )

    raw = completion.choices[0].message.content.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1] if "\n" in raw else raw[3:]
        if raw.endswith("```"):
            raw = raw[:-3]
        raw = raw.strip()

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {
            "hidden_triggers": ["Analysis could not be completed"],
            "cognitive_distortions": ["Please try again"],
            "emotional_pattern": "Unable to determine",
            "wellness_score": 5,
            "action_plan": ["Continue talking to Maa about your day"]
        }
