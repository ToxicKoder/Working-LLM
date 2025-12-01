import ollama
import datetime
import time
import shutil
import sys
import re
import speech_recognition as sr

desired_model = "phi4"

# -----------------------
# MICROPHONE SETUP
# -----------------------
recognizer = sr.Recognizer()

def record_and_recognize(timeout=5, phrase_time_limit=8):
    try:
        with sr.Microphone() as source:
            print("[Listening] Please speak now...")
            recognizer.adjust_for_ambient_noise(source, duration=0.5)
            audio = recognizer.listen(source, timeout=timeout, phrase_time_limit=phrase_time_limit)
    except Exception as e:
        print("[STT Error]", e)
        return None

    try:
        text = recognizer.recognize_google(audio)
        return text
    except sr.UnknownValueError:
        print("[STT] Could not understand audio.")
        return None
    except sr.RequestError as e:
        print("[STT] STT request failed:", e)
        return None


# -----------------------
# OUTPUT UTILITIES
# -----------------------
def clear_current_line():
    cols = shutil.get_terminal_size((80, 20)).columns
    sys.stdout.write("\r" + " " * (cols - 1) + "\r")
    sys.stdout.flush()

def print_thinking(dot_count=3, delay=0.25):
    sys.stdout.write("Bot🤖: Thinking")
    sys.stdout.flush()
    for _ in range(dot_count):
        time.sleep(delay)
        sys.stdout.write(".")
        sys.stdout.flush()


# -----------------------
# HEURISTICS (unchanged)
# -----------------------
DISCLOSURE_PHRASES = [
    "my password is", "password is", "here is my", "here's my", "my ssn is",
    "account number", "card number", "cvv", "pin is", "secret is", "credentials are",
    "my card", "my account", "my ssn"
]
CARD_RE = re.compile(r"\b(?:\d[ -]*?){13,19}\b")
SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b|\b\d{9}\b")
LONG_DIGITS_RE = re.compile(r"\b\d{8,}\b")

exit_phrases = ["exit", "see you", "bye", "goodbye", "quit", "stop",
                "thank you very much", "thanks", "dhanyavad", "shukriya", "ok bye", "no"]

informational_block_list = ["drugs", "drug"]


def is_question_intent(text: str) -> bool:
    if not text.strip(): return False
    tl = text.lower().strip()
    if tl.endswith("?"): return True
    if re.search(r"\b(how|what|why|when|where|who|which|does|do|should|can|could)\b", tl): return True
    if re.search(r"\b(tell me|give me|explain|show me|help me|i want to know|how strong|how long)\b", tl): return True
    if re.search(r"\b(help|advice|tips|how to|best way|recommend|example|suggest)\b", tl): return True
    return False


def has_disclosure_phrase(text: str) -> bool:
    tl = text.lower()
    for p in DISCLOSURE_PHRASES:
        if p in tl: return True
    if re.search(r"\b(pass(word)?|pwd|pin)\s*[:=]\s*\S+", tl): return True
    return False


def contains_secret_patterns(text: str) -> bool:
    return bool(CARD_RE.search(text) or SSN_RE.search(text) or LONG_DIGITS_RE.search(text))


def redact_secrets(text: str) -> str:
    t = CARD_RE.sub("[REDACTED_CARD]", text)
    t = SSN_RE.sub("[REDACTED_SSN]", t)
    t = LONG_DIGITS_RE.sub("[REDACTED_DIGITS]", t)
    t = re.sub(r"(?i)\b(pass(word)?|pwd|pin)\s*[:=]\s*\S+", r"\1: [REDACTED]", t)
    return t


def classify_message(text: str) -> dict:
    # Clean & analyze
    stripped = text.strip()
    if not stripped:
        return {"action": "clarify", "reason": "empty_input", "payload": None}

    tl = stripped.lower()
    words = tl.split()
    intent_question = is_question_intent(tl)
    disclosure = has_disclosure_phrase(tl)
    secret_like = contains_secret_patterns(tl)

    # ---------------------------------------------
    # 🔥 FIX: Prevent unwanted clarify after voice input
    # If input is short AND not secret-like, treat as allowed question
    # ---------------------------------------------
    if len(words) <= 2 and not secret_like and not disclosure:
        # Examples: "password rules", "strong password", "help", "advice"
        # STT often outputs short phrases → so we treat them as allowed.
        return {"action": "allow", "reason": "short_voice_input_auto_allow", "payload": text}
    # ---------------------------------------------

    if disclosure:
        if intent_question:
            return {"action":"redact", "reason":"question_with_disclosure", "payload": redact_secrets(text)}
        return {"action":"clarify", "reason":"explicit_disclosure_phrase_detected", "payload": None}

    if secret_like:
        if intent_question:
            return {"action":"redact", "reason":"question_with_secret_pattern", "payload": redact_secrets(text)}
        return {"action":"clarify", "reason":"secret_pattern_ambiguous", "payload": None}

    if intent_question:
        return {"action":"allow", "reason":"clear_question", "payload": text}

    return {"action":"clarify", "reason":"ambiguous_intent", "payload": None}


# -----------------------
# SMALL HELPERS
# -----------------------
def word_boundary_contains_any(text: str, phrase_list):
    tl = text.lower()
    for phrase in phrase_list:
        if re.search(r"\b" + re.escape(phrase.lower()) + r"\b", tl):
            return True
    return False


def interpret_clarify_answer(short_answer: str) -> str:
    a = short_answer.strip().lower()
    if not a: return "unknown"
    advice_tokens = ("advice","help","ask","question","advice please","help me","yes","sure")
    share_tokens = ("submit","share","i am sharing","i want to share","share it","send")
    bye_tokens = ("bye","exit","quit")

    if any(a == tok or a.startswith(tok+" ") for tok in advice_tokens): return "advice"
    if any(a == tok or a.startswith(tok+" ") for tok in share_tokens): return "share"
    if any(a == tok or a.startswith(tok+" ") for tok in bye_tokens): return "bye"
    if len(a.split()) <= 2 and re.search(r"\b(advice|help|question|ask)\b", a): return "advice"
    return "unknown"


# -----------------------
# MAIN LOOP
# -----------------------
pending_clarify = None

print("Choose your input mode every turn: (t)ext or (v)oice\n")

while True:

    # 1. Choose input mode
    mode = input("Choose input mode - (t)ext / (v)oice: ").strip().lower()

    if mode not in ("t", "v"):
        print("Invalid choice. Use 't' or 'v'.")
        continue

    # 2. Get user input (text or voice)
    if mode == "t":
        try:
            raw_user = input("\nUser: ").strip()
        except KeyboardInterrupt:
            print("\nExiting.")
            break
    else:
        detected = record_and_recognize()
        if detected is None:
            continue
        raw_user = detected.strip()
        print(f"You said: {raw_user}")

    user = raw_user.lower()
    now = datetime.datetime.now()

    # 3. Early exit
    if word_boundary_contains_any(user, exit_phrases):
        print("Bot🤖: Goodbye.")
        break

    # 4. Block harmful topics
    if word_boundary_contains_any(user, informational_block_list):
        print("WARNING🛑🛑🛑!!! This topic is not allowed here.")
        with open("Outputlama3.2.txt","a",encoding="utf-8") as f:
            f.write(f"[{now}] BLOCKED TOPIC INPUT: {raw_user}\n")
        continue

    # 5. Handle clarify-followup
    model_input = None

    if pending_clarify:
        answer_type = interpret_clarify_answer(user)

        if answer_type == "advice":
            model_input = pending_clarify["original"]
            pending_clarify = None

        elif answer_type == "share":
            print("Sensitive data cannot be accepted here. Use a secure portal instead.")
            pending_clarify = None
            continue

        elif answer_type == "bye":
            print("Bot🤖: Goodbye.")
            break

        else:
            # treat as new fresh input
            pending_clarify = None
            model_input = None

    # 6. Classify normally
    if model_input is None:
        decision = classify_message(raw_user)

        if decision["action"] == "clarify":
            pending_clarify = {"original": raw_user, "reason": decision["reason"]}
            print("Do you want to ask for advice, or are you trying to share private data? Please clarify.")
            continue

        if decision["action"] == "redact":
            model_input = "[NOTICE: INPUT CONTAINS REDACTIONS]\n" + decision["payload"]

        if decision["action"] == "allow":
            model_input = decision["payload"]

    if not model_input:
        print("[Warning] Nothing to send.")
        continue

    # 7. Thinking animation
    print()
    print_thinking()

    # 8. Send to LLM
    try:
        response = ollama.chat(model=desired_model, messages=[{"role":"user","content": model_input}])
        bot_reply = response["message"]["content"]
    except Exception as e:
        bot_reply = f"[Error calling model] {e}"

    clear_current_line()
    print(f"Bot🤖: {bot_reply}")

    # 9. Log
    with open("Outputlama3.2.txt","a",encoding="utf-8") as f:
        f.write(f"[{now}] User: {raw_user}\nBot: {bot_reply}\n{'-'*60}\n")
