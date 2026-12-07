"""The main story: sleep -> wake -> listen -> understand -> think -> speak.

Barge-in: if you interrupt while DAS is thinking or talking, the reply stops and
DAS goes straight back to listening (no second wake word needed).

Conversation mode: after a request that started with the wake word, DAS keeps listening for the
next one after each reply (follow_up). Each round is still one request and one reply. It ends
when you say so ("thank you"), close the window, stay quiet for 120 s, or something else needs
DAS (an alarm, a typed request, a video starting).

Morning briefing (backend/briefing/daily.py): on "good morning", or after the first request that
started with the wake word between 8 and 12, once a day.
"""

import queue
import re
import secrets
import threading
import time

from backend import alert_text, config, ring, startup
from backend.audio import chime, failover, local_stt, local_tts, other_audio
from backend.audio.player import Player
from backend.audio.record import MicError, Microphone, SileroVAD, record_command, wait_for_speech
from backend.audio.stt import speech_to_text
from backend.audio.wake import is_wake_word, load_wake_model, wait_for_wake_word
from backend.brain import router
from backend.brain.agent import Agent
from backend.briefing import daily
from backend.coding import command as coding_command
from backend.coding import job as coding
from backend.conversation import Conversation, is_end, why_ignore
from backend.errors import console_line, friendly_message
from backend.memory import embed, sensitive, store
from backend.observability.latency import TurnTimer
from backend.safety.approve import ApprovalGate
from backend.scheduler import Scheduler
from backend.tools import google_auth, windows_settings
from backend.tools.executor import Executor
from backend.tools.memory_tools import wants_remember
from backend.turn import ECHO_MARGIN_SECONDS, Turn

ERROR_SHOW_SECONDS = 2.0     # how long the orb stays in the error state
MIC_RETRY_SECONDS = 3        # when the microphone cannot be opened (start-up, unplugged)
WAKING_SECONDS = 0.3         # lets the "waking" flash play; the mic keeps buffering meanwhile
TEST_PHRASE = "test approval"
MAX_TYPED_WAITING = 3        # typed requests that can wait while DAS is busy
CHIME_WAIT_SECONDS = 2.0     # the longest the goodbye chime may take
# Ending a conversation for these makes a sound. (An alarm, a typed request or a video do not.)
CHIME_ENDINGS = ("goodbye", "quiet", "ignored", "closed")


class AnyEvent:
    """Looks "set" when any of the events is: what wakes DAS from waiting for the wake word."""

    def __init__(self, *events):
        self.events = events

    def is_set(self):
        return any(event.is_set() for event in self.events)


class Assistant:
    dashboard = None        # backend/dashboard.py; set by main.py

    def __init__(self):
        self.ui = None                       # set by attach_ui()
        self.gate = ApprovalGate(self.send)
        self.executor = Executor()
        self.state = "sleeping"
        self.startup = startup.StartupReport(send=self.send)    # the loading screen
        self.mic = None
        self.player = None
        self.limits = router.Limits(config.GROQ_LIMITS_FILE)
        failover.health().on_change = self.refresh_ui
        self.scheduler = Scheduler(on_missed=self.send_missed)      # started in run()
        self.alert_actions = queue.Queue()                          # Stop / Snooze buttons
        self.current_alert = None                                   # what is ringing now, for the UI
        self.typed = queue.Queue(maxsize=MAX_TYPED_WAITING)         # (text, speak) from the UI
        self.typed_event = threading.Event()
        self.conversation_on = True                 # the "Keep listening after a reply" setting
        self.conversation = None                    # a Conversation while one is going on
        self.close_requested = threading.Event()    # the window was closed
        self.reply_ended_at = None                  # when DAS's last reply stopped sounding
        self.end_after_reply = None                 # why the last reply ends the conversation
        self.briefing_pending = False               # give it after the next answered request

    # ---------- talking to the UI ----------
    def attach_ui(self, ui):
        self.ui = ui

    def send(self, message):
        if message.get("type") == "state":
            # Turn sends its own states ("speaking", "approval"...). levels() must know them,
            # or the orb gets no mic or speech loudness during a reply.
            self.state = message["state"]
        if self.ui is not None:
            self.ui.send(message)

    def notices(self):
        """Everything worth a banner, as one string ("" = nothing)."""
        health = failover.health()
        lines = [google_auth.login_notice()]
        if health.offline():
            lines.append("Sarvam credits are out, using offline voice." if health.out_of_credits
                         else "Using offline voice (Sarvam is not working).")
        elif health.usage.is_low():
            lines.append(f"Sarvam credits are low: about Rs {health.usage.remaining():.0f} left (estimate).")
        lines.append(self.limits.notice())
        if not embed.is_installed():
            lines.append("Memory search is basic until the model is downloaded: "
                         "python -m backend.memory.models")
        lines.append(daily.github_notice())
        if not (local_stt.is_installed() and local_tts.is_installed()):
            lines.append("Offline voice is not set up: python -m backend.audio.local_models")
        return " ".join(line for line in lines if line)

    def usage_message(self):
        return {"type": "usage", "sarvam": failover.health().usage.summary(), "groq": self.limits.status()}

    def refresh_ui(self):
        """The banner and the side panel's usage figures."""
        self.send({"type": "notice", "text": self.notices()})
        self.send(self.usage_message())
        self.send(self.memory_message())
        if self.dashboard is not None:
            self.dashboard.refresh()

    def memory_message(self):
        """How many memories there are, for Settings."""
        try:
            number = store.count()
        except Exception as e:
            print(f"[DAS] Could not count the memories ({type(e).__name__}).")
            number = 0
        return {"type": "memory", "count": number}

    def forget_everything(self):
        """The Settings button (confirmed there). Called on the UI server's thread."""
        number = store.delete_all()
        agent = getattr(self, "agent", None)
        if agent is not None:
            agent.history.clear()                  # the chat so far still says some of it
        print(f"[DAS] Forgot everything ({number} memories).")
        self.send(self.memory_message())

    def missed_message(self):
        return {"type": "missed", "items": [{"id": row["id"], "text": alert_text.short_line(row)}
                                            for row in self.scheduler.missed()]}

    def send_missed(self):
        self.send(self.missed_message())

    def alert_messages(self):
        """For a UI that just connected: what is ringing, and what was missed."""
        ringing = self.current_alert
        return ([ringing] if ringing else []) + [self.missed_message()]

    def alert_action(self, alert_id, action):
        """A button in the UI. Only for the ring that is going on right now."""
        ringing = self.current_alert
        if ringing and ringing["id"] == alert_id and action in ("stop", "snooze"):
            self.alert_actions.put(action)

    def typed_input(self, text, speak):
        """Called on the UI server's thread. The voice loop picks it up when it is free."""
        try:
            self.typed.put_nowait((text, speak))
        except queue.Full:
            print("[DAS] Too many typed requests are waiting; this one was dropped.")
            return
        self.typed_event.set()

    def close_conversation(self):
        """Called on the UI server's thread: the window was closed."""
        self.close_requested.set()

    def set_conversation(self, on):
        """Called on the UI server's thread: the Settings switch."""
        self.conversation_on = on

    def turn_wifi_on(self):
        """Needs no internet and no model. Returns True if it worked."""
        try:
            windows_settings.set_radio("wifi", True)
        except Exception as e:
            print(f"[DAS] Could not turn Wi-Fi on ({type(e).__name__}).")
            return False
        print("[DAS] Wi-Fi turned on.")
        return True

    def wifi_on_from_tray(self):
        """Called on the UI server's thread, so the work goes to another one."""
        threading.Thread(target=self.turn_wifi_on, daemon=True).start()

    def answer_wifi_on(self, lang, silent):
        """"Wi-Fi on", spoken or typed: handled here, because the model may be unreachable."""
        lang = "ml-IN" if lang == "ml-IN" else "en-IN"
        ok = self.turn_wifi_on()
        line = (windows_settings.WIFI_ON_LINE if ok else windows_settings.WIFI_ON_FAILED)[lang]
        if silent:
            self.send({"type": "caption", "who": "das", "text": line, "lang": lang, "final": True})
            return False, None
        result = self.say(line, lang)
        self.reply_ended_at = result.sound_ended_at
        return result.barge_in, None

    def set_state(self, name):
        self.state = name
        self.send({"type": "state", "state": name, "tool": None})

    def levels(self):
        """(mic, speech) loudness for the UI. Each is only non-zero in its own state."""
        mic = self.mic.level if self.mic and self.state in ("listening", "approval") else 0.0
        speech = self.player.level if self.player and self.state in ("speaking", "approval") else 0.0
        return mic, speech

    def show_error(self, error):
        print(f"[DAS] Error: {console_line(error)}")       # full detail: console only
        self.send({"type": "state", "state": "error", "tool": None})   # first: other states clear the text
        self.send({"type": "error", "message": friendly_message(error)})
        self.state = "error"
        time.sleep(ERROR_SHOW_SECONDS)

    # ---------- the loop ----------
    def run(self):
        report = self.startup                 # the loading screen: one line per real step
        startup.run_checks(report)            # network, Groq, Google: on their own threads
        with report.step("tools", "The tools could not be set up"):
            self.agent = Agent(self.limits)
        with report.step("wake", "The wake word model could not load"):
            self.wake = load_wake_model()
        report.ok("wake")
        with report.step("speech", "Speech could not start"):
            self.vad = SileroVAD()
            self.mic = Microphone()
            self.player = Player()
            self.open_microphone_when_ready() # the speaker is opened per reply, see Player.start()
            self.mic.watch_devices()
        report.ok("speech", "offline voice" if failover.health().offline() else "online voice")
        with report.step("tools", "The reminders could not start"):
            self.scheduler.start()
        report.ok("tools")
        # Only logs the listed folders that cannot be used. It runs git, so not on this thread.
        threading.Thread(target=coding_command.check_projects, name="check-projects",
                         daemon=True).start()
        startup.load_memory_model(report, then=store.backfill)
        print(f"[DAS] Ready (barge-in: {config.BARGE_IN}). Press Ctrl+C to quit.")

        barged_in = False
        preroll = None
        try:
            while True:
                try:
                    barged_in, preroll = self.one_round(barged_in, preroll)
                except MicError as e:
                    barged_in = False
                    self.end_conversation("error")
                    self.show_error(e)
                    try:
                        self.mic.restart()
                    except Exception as restart_error:   # try again on the next loop
                        print(f"[DAS] Could not reopen the microphone: {restart_error}")
                except Exception as e:                    # keep DAS alive if one request fails
                    barged_in = False
                    self.end_conversation("error")
                    self.show_error(e)
        except KeyboardInterrupt:
            print("\n[DAS] Bye!")
        finally:
            coding.manager.shutdown()         # no claude process is left behind
            self.scheduler.stop()
            self.set_state("sleeping")
            self.player.stop()
            self.player.close()
            self.mic.stop()

    def open_microphone_when_ready(self):
        """Open the mic. Right after Windows login the audio system may not be ready yet, so
        do not crash: show the error orb and try again every few seconds."""
        while True:
            try:
                self.mic.start()
                return
            except Exception as e:
                print(f"[DAS] The microphone is not ready ({type(e).__name__}); trying again.")
                self.startup.fail("speech", "Microphone not ready, retrying…")
                self.show_error(e)
                time.sleep(MIC_RETRY_SECONDS)
                try:
                    self.mic._refresh()           # forget the old device list
                except Exception:
                    pass

    def one_round(self, barged_in, preroll):
        """One wake -> listen -> answer round. Returns (barged_in, preroll) for the next one."""
        timer = TurnTimer()

        if barged_in:
            self.set_state("listening")            # already awake: no wake word needed
        elif self.conversation is not None:
            return self.follow_up()
        else:
            if self.scheduler.due_event.is_set():
                return self.ring_now()
            if not self.typed.empty():
                return self.respond_typed()
            if coding.manager.done_event.is_set():     # only here: DAS is idle
                return self.tell_coding_job()
            self.set_state("sleeping")
            took = wait_for_wake_word(self.wake, self.mic,
                                      interrupt=AnyEvent(self.scheduler.due_event, self.typed_event,
                                                         coding.manager.done_event))
            if took is None:
                if self.scheduler.due_event.is_set():
                    return self.ring_now()
                if not self.typed.empty():
                    return self.respond_typed()
                return self.tell_coding_job() if coding.manager.done_event.is_set() else (False, None)
            timer.set("wake", took)
            self.briefing_pending = daily.is_due()
            self.set_state("waking")
            time.sleep(WAKING_SECONDS)
            self.set_state("listening")
            if self.conversation_on:
                self.conversation = Conversation()
                self.close_requested.clear()
                self.reply_ended_at = self.end_after_reply = None

        heard = self.listen(timer, preroll)
        if heard is None:
            if not barged_in:
                self.conversation = None           # you woke DAS and said nothing
            return False, None
        return self.answer_heard(timer, heard)

    def answer_heard(self, timer, heard):
        """Answer what was said, unless it only ends the conversation."""
        if self.conversation is not None:
            if is_end(heard[0]):                   # no model is asked
                self.end_conversation("goodbye")
                return False, None
            self.conversation.request_answered()
        outcome = self.respond(timer, *heard)
        # The first request of the morning is answered first, then the briefing. Not after an
        # interruption, a failure or a video.
        if self.briefing_pending and not outcome[0] and self.end_after_reply is None and daily.is_due():
            self.briefing_pending = False
            return self.give_briefing(heard[1])
        return outcome

    # ---------- conversation mode ----------
    def why_stop_listening(self):
        """Why the conversation cannot go on, or None."""
        if not self.conversation_on:
            return "turned off"
        if self.close_requested.is_set():
            return "closed"
        if self.scheduler.due_event.is_set():
            return "alarm"
        if not self.typed.empty():
            return "typed request"
        return self.end_after_reply

    def end_conversation(self, why):
        if self.conversation is None:
            return
        self.conversation = None
        self.end_after_reply = None
        self.send({"type": "follow_up", "on": False})
        print(f"[DAS] Conversation ended: {why}.")
        if why in CHIME_ENDINGS:
            self.play_goodbye()

    def play_goodbye(self):
        """A short soft sound. It costs nothing, and a failure is not worth an error."""
        try:
            self.player.new_turn()
            self.player.start()
            self.player.add("", chime.pattern("goodbye"))
            deadline = time.monotonic() + CHIME_WAIT_SECONDS
            while not self.player.is_idle() and time.monotonic() < deadline:
                time.sleep(0.02)
        except Exception as e:
            print(f"[DAS] Could not play the goodbye sound ({type(e).__name__}).")
        finally:
            self.player.close()

    def follow_up(self):
        """One wait for the next request of a conversation, without the wake word.
        Returns (barged_in, preroll) like one_round."""
        why = self.why_stop_listening()
        if why:
            self.end_conversation(why)
            return False, None
        self.set_state("listening")
        self.send({"type": "follow_up", "on": True})
        self.drop_own_voice()
        self.wake.reset()
        heard = wait_for_speech(
            self.mic, self.vad, config.CONVERSATION_IDLE_SECONDS - self.conversation.quiet_seconds,
            should_stop=lambda: self.why_stop_listening() is not None, room=self.mic.room_level(),
            other_playing=other_audio.other_app_playing,
            heard_wake=lambda frame: is_wake_word(self.wake, frame)[0])
        self.conversation.quiet_seconds += heard.waited
        if heard.kind in ("stopped", "timeout"):
            self.end_conversation(self.why_stop_listening() or "quiet")
            return False, None

        self.send({"type": "follow_up", "on": False})
        timer = TurnTimer()
        if heard.kind == "wake":                   # you called: a normal request
            self.set_state("waking")
            time.sleep(WAKING_SECONDS)
            self.set_state("listening")
            request = self.listen(timer)
            if request is None:
                return False, None                 # still in the conversation
            return self.answer_heard(timer, request)

        request = self.listen(timer, heard.preroll, follow_up=True)
        if self.why_stop_listening():              # closed, or an alarm, while you were talking
            self.end_conversation(self.why_stop_listening())
            return False, None
        text, lang = (request[0], request[1]) if request else ("", "en-IN")
        why = None if request and is_end(text) else why_ignore(text, lang)
        if why:
            self.conversation.ignored += 1
            print(f"[DAS] Follow-up rejected: {why} (loudness {heard.ratio:.1f}x the room).")
            if self.conversation.ignored >= config.CONVERSATION_MAX_IGNORED:
                self.end_conversation("ignored")
            return False, None
        return self.answer_heard(timer, request)

    def drop_own_voice(self):
        """After a reply: forget what the microphone heard while DAS was still audible."""
        if self.reply_ended_at is None:
            return                                 # already done, or nothing was said
        cut_at = self.reply_ended_at + ECHO_MARGIN_SECONDS
        self.mic.keep_recent(max(0.0, time.perf_counter() - cut_at))
        self.reply_ended_at = None

    def listen(self, timer, preroll=None, follow_up=False):
        """Record one request and write it down. Returns (text, language, when you stopped
        talking), or None if there is nothing to answer. follow_up: nobody called DAS, so a
        sound it cannot write down is passed over without a word."""
        if follow_up:
            recording = record_command(self.mic, self.vad, preroll=preroll,
                                       should_stop=lambda: self.why_stop_listening() is not None)
        else:
            recording = record_command(self.mic, self.vad, preroll=preroll)
        if recording is None:
            print("[DAS] Didn't hear anything.")
            return None
        audio, quiet_seconds = recording
        speech_end_at = time.perf_counter() - quiet_seconds
        timer.set("vad", quiet_seconds * 1000)

        self.set_state("thinking")
        timer.start("stt")
        timer.count("stt_calls")
        try:
            text, lang = speech_to_text(audio)
        except local_stt.OfflineEnglishOnly as e:
            print(f"[DAS] Offline speech-to-text could not understand that ({e}).")
            if not follow_up:
                self.say_english_only(timer)
            return None
        timer.stop("stt")
        timer.extra["stt_engine"] = failover.health().engines["stt"]
        for stage in ("wake", "vad", "stt"):
            self.send_latency(timer, stage)
        if not text:
            return None
        self.send({"type": "caption", "who": "user", "text": text, "lang": lang, "final": True})
        return text, lang, speech_end_at

    def respond_typed(self):
        """Answer the oldest typed request. Returns (barged_in, preroll)."""
        self.typed_event.clear()
        try:
            text, speak = self.typed.get_nowait()
        except queue.Empty:
            return False, None
        if not self.typed.empty():
            self.typed_event.set()
        # There is no speech-to-text to say which language this is: the script decides.
        lang = "ml-IN" if any("ഀ" <= c <= "ൿ" for c in text) else "en-IN"
        timer = TurnTimer()
        timer.extra["typed"] = True
        self.set_state("thinking")
        self.send({"type": "caption", "who": "user", "text": text, "lang": lang, "final": True})
        return self.respond(timer, text, lang, None, typed=True, silent=not speak)

    def respond(self, timer, text, lang, speech_end_at, typed=False, silent=False):
        """Answer one request. Returns (barged_in, preroll)."""
        self.reply_ended_at = self.end_after_reply = None
        if windows_settings.is_wifi_on_request(text):
            return self.answer_wifi_on(lang, silent)
        if wants_remember(text) and sensitive.is_sensitive(text, strict=False):
            return self.refuse_secret(lang, silent)         # never reaches the model or the log
        # A silent typed reply leaves the "you missed..." notice for the next spoken one.
        if self.scheduler.missed() and not silent:
            if self.tell_missed(lang):                 # you interrupted: listen again
                return True, None
            speech_end_at = None                       # the wait was the notice, not DAS being slow
        if daily.is_good_morning(text):
            self.briefing_pending = False
            return self.give_briefing(lang, text, silent)

        turn = Turn(self.agent, self.player, self.mic, self.wake, self.vad,
                    self.send, timer, lang, speech_end_at, gate=self.gate, executor=self.executor,
                    silent=silent)
        if not silent:
            self.player.start()   # opening takes 0.25-0.4 s; it overlaps with the LLM thinking
        try:
            if config.DEV and self.is_test_phrase(text):
                # Runs the hidden test tool through the real approval path (spoken + buttons).
                result = turn.run(script_tool="test_action")
            else:
                result = turn.run(user_text=text)
        finally:
            self.player.close()   # closed again before we listen for the wake word
            # Mail and calendar turns are private: no words of them reach the console.
            how = f"typed, {lang}" if typed else lang
            if turn.ctx.private:
                print(f"[You ({how})] (hidden: private turn)")
            else:
                print(f"[You ({how})] {text}")

        # A reply made with a remembered fact may repeat it: your words are logged, not the reply.
        if turn.ctx.private or getattr(turn.ctx, "used_memory", False):
            print("[DAS] (reply hidden: private turn)")
        else:
            print(f"[DAS] {result.spoken}{'…' if result.barge_in else ''}")
        self.reply_ended_at = result.sound_ended_at
        if getattr(turn.ctx, "forgot", False):
            self.agent.history.clear()             # the chat so far still says what was deleted
        if getattr(turn.ctx, "full_caption", ""):
            self.send({"type": "caption", "who": "das", "lang": lang, "final": True,
                       "text": turn.ctx.full_caption})
        if getattr(turn.ctx, "end_conversation", False):
            self.end_after_reply = "media started"
        elif result.error is not None:
            self.end_after_reply = "error"
        timer.finish()
        if self.dashboard is not None:
            self.dashboard.turn_done(timer.values)
        self.refresh_ui()
        for stage in ("llm_first_token", "tts_first_audio", "total"):
            self.send_latency(timer, stage)
        if result.error is not None:
            time.sleep(ERROR_SHOW_SECONDS)

        if result.barge_in:
            # "voice" mode keeps the last 0.5 s so your first words are not lost.
            # In "wake" mode that audio is the wake word itself, which is not part of the command.
            return True, (self.mic.recent() if config.BARGE_IN == "voice" else None)
        return False, None

    # ---------- lines DAS words itself (no model) ----------
    def refuse_secret(self, lang, silent):
        """"Remember my password is ...": refused here, before the model or the history see it."""
        lang = "ml-IN" if lang == "ml-IN" else "en-IN"
        line = sensitive.REFUSAL[lang]
        print("[You] (hidden: it holds something Sahayi does not keep)")
        if silent:
            self.send({"type": "caption", "who": "das", "text": line, "lang": lang, "final": True})
            return False, None
        return self.after_fixed(self.say(line, lang))

    def give_briefing(self, lang, request=None, silent=False):
        """The morning briefing. request: your words, if you asked for it. Returns
        (barged_in, preroll)."""
        lang = "ml-IN" if lang == "ml-IN" else "en-IN"
        self.set_state("thinking")
        made = daily.build(lang)
        print(f"[DAS] Briefing: {made.counts}.")
        if silent:
            self.send({"type": "caption", "who": "das", "lang": lang, "final": True,
                       "text": made.full_text or " ".join(made.sentences)})
            result = None
        else:
            result = self.say(" ".join(made.sentences), lang, private=True)
            if made.full_text:
                self.send({"type": "caption", "who": "das", "lang": lang, "final": True,
                           "text": made.full_text})
        if result is None or result.spoken:           # interrupting it counts as given
            daily.mark_given()
            if request:
                self.agent.add_user(request)
            self.agent.add_assistant(daily.HISTORY_NOTE)      # not what was in it
        self.refresh_ui()
        return (False, None) if result is None else self.after_fixed(result)

    def after_fixed(self, result):
        """What a spoken fixed line leaves behind. Returns (barged_in, preroll)."""
        self.reply_ended_at = result.sound_ended_at
        if result.error is not None:
            self.end_after_reply = "error"
        if result.barge_in:
            return True, (self.mic.recent() if config.BARGE_IN == "voice" else None)
        return False, None

    # ---------- the coding job ----------
    def tell_coding_job(self):
        """Say a finished coding job's summary; the whole answer goes to the screen. Called only
        when DAS is idle. Claude's words are outside text: never sent to the model or the log.
        Returns (barged_in, preroll)."""
        report = coding.manager.take()
        if report is None:
            return False, None
        self.send({"type": "caption", "who": "das", "lang": report["lang"], "final": True,
                   "text": coding.screen(report)})
        if report["silent"]:                          # asked by typing, spoken replies off
            return False, None
        return self.after_fixed(self.say(" ".join(coding.spoken(report)), report["lang"], private=True))

    # ---------- reminders, timers, alarms ----------
    def say(self, line, lang, private=False):
        """Speak one fixed text (no LLM). Returns the TurnResult. private: keep it off the log."""
        turn = Turn(self.agent, self.player, self.mic, self.wake, self.vad,
                    self.send, TurnTimer(), lang, gate=self.gate, executor=self.executor)
        turn.ctx.private = private
        self.player.start()
        try:
            return turn.run(fixed_reply=line)
        finally:
            self.player.close()

    def tell_missed(self, lang):
        """Say what was missed, once. Returns True if you interrupted."""
        rows = self.scheduler.missed()
        lang = "ml-IN" if lang == "ml-IN" else "en-IN"
        result = self.say(alert_text.missed_sentence(rows, lang), lang)
        # In the log with your own words hidden: kinds and times are enough to check it.
        hidden = [{**dict(row), "text": "(text hidden)" if row["text"] else ""} for row in rows]
        outcome = ("interrupted" if result.barge_in else
                   "said" if result.spoken and result.error is None else "NOT spoken, will try again")
        print(f"[DAS] Missed notice ({outcome}): {alert_text.missed_sentence(hidden, lang)}")
        # Cutting it off counts as told (you chose to); a failure to speak does not.
        if result.barge_in or (result.spoken and result.error is None):
            self.scheduler.told(rows)
            if len(rows) > alert_text.MISSED_SPOKEN:
                self.send({"type": "caption", "who": "das", "lang": "en-IN", "final": True,
                           "text": " · ".join(alert_text.short_line(row) for row in rows)})
            self.send_missed()
        return result.barge_in

    def ring_now(self):
        """Ring what is due. Returns (barged_in, preroll) like one_round."""
        rows = self.scheduler.take()
        if not rows:
            return False, None
        while not self.alert_actions.empty():                # old button presses
            self.alert_actions.get_nowait()
        kinds = [row["kind"] for row in rows]
        kind = next(k for k in ("alarm", "timer", "reminder") if k in kinds)
        alert_id = secrets.token_hex(8)
        self.current_alert = {"type": "alert", "id": alert_id, "kind": kind,
                              "text": " · ".join(alert_text.short_line(row) for row in rows)}
        self.set_state("speaking")
        self.send(self.current_alert)
        for row in rows:
            self.send({"type": "caption", "who": "das", "lang": row["lang"], "final": True,
                       "text": alert_text.announcement(row, row["lang"])})
        ended = None
        info = {}
        try:
            ended = ring.ring(rows, self.player, self.mic, self.wake, self.alert_actions, info)
        finally:
            self.current_alert = None
            self.send({"type": "alert_end", "id": alert_id})
            if ended is None:                                # it failed: tell you later
                self.scheduler.miss(rows)
        print(f"[DAS] Ringing ended: {ended}.")
        if ended == "wake" and any(kind in ring.LOUD_KINDS for kind in kinds):
            # Still "ringing" in the database until you say stop or snooze.
            return self.after_ring(rows, info.get("woke_at") or time.perf_counter())
        if ended == "timeout":
            self.scheduler.miss(rows)
        elif ended == "snooze":
            self.scheduler.snooze(rows, config.SNOOZE_MINUTES)
        else:
            self.scheduler.done(rows)                        # stop, spoken, or the wake word
        if ended == "wake":                                  # it was only a reminder
            return self.listen_and_respond()
        return False, None

    def listen_and_respond(self):
        """A normal request without the wake word."""
        timer = TurnTimer()
        self.set_state("listening")
        heard = self.listen(timer)
        if heard is None:
            return False, None
        return self.respond(timer, *heard)

    def after_ring(self, rows, woke_at):
        """The wake word stopped an alarm or timer. The next thing you say can ONLY be stop or
        snooze (never a normal request, so a mishearing cannot lose the alarm). Unclear: ask
        once. Still unclear, or anything goes wrong: snooze."""
        lang = rows[0]["lang"]
        turn = Turn(self.agent, self.player, self.mic, self.wake, self.vad,
                    self.send, TurnTimer(), lang, gate=self.gate, executor=self.executor)
        command, minutes = "snooze", config.SNOOZE_MINUTES
        try:
            self.set_state("listening")
            answer, heard_lang = turn.listen_for_alert_answer(
                woke_at, alert_text.parse_answer, alert_text.stop_or_snooze(lang), lang)
            if answer is not None:
                command, minutes = answer
                lang = heard_lang if heard_lang in ("ml-IN", "en-IN") else lang
        except Exception as e:
            print(f"[DAS] Could not hear stop or snooze ({type(e).__name__}).")
        finally:                                  # even if DAS is shutting down right now
            self.player.close()
            if command == "stop":
                self.scheduler.done(rows)
            else:
                self.scheduler.snooze(rows, minutes)
        print(f"[DAS] Alert answer: {command}" + (f" {minutes} min." if command == "snooze" else "."))
        line = alert_text.stopped(lang) if command == "stop" else alert_text.snoozed(minutes, lang)
        return self.say(line, lang).barge_in, None

    def say_english_only(self, timer):
        """Offline and not understood: say so once per offline spell, afterwards only show it."""
        health = failover.health()
        message = health.english_only_message()
        if message is None:
            print(f"[DAS] (already said \"{failover.ENGLISH_ONLY_TEXT}\"; shown on screen only)")
            self.send({"type": "caption", "who": "das", "text": failover.ENGLISH_ONLY_TEXT,
                       "lang": "en-IN", "final": True})
            return
        turn = Turn(self.agent, self.player, self.mic, self.wake, self.vad,
                    self.send, timer, "en-IN", gate=self.gate, executor=self.executor)
        self.player.start()
        try:
            result = turn.run(fixed_reply=message)
        finally:
            self.player.close()
        if result.spoken and not result.barge_in and result.error is None:
            health.english_only_was_said()
            print(f"[DAS] {result.spoken}")
        else:
            print(f"[DAS] \"{message}\" was not fully spoken; it will be tried again.")
        self.refresh_ui()

    def send_latency(self, timer, stage):
        if stage in timer.values:
            self.send({"type": "latency", "stage": stage, "ms": timer.values[stage]})

    @staticmethod
    def is_test_phrase(text):
        """DAS_DEV only: saying "test approval" shows the Approve / Cancel buttons."""
        return re.sub(r"[^a-z ]", "", text.lower()).strip() == TEST_PHRASE
