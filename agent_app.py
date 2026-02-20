# agent_app.py
# UI-only wrapper around your existing voice_agent.py (no edits needed in voice_agent.py)

import sys
import traceback
from pathlib import Path

import voice_agent as va

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QApplication, QWidget, QPushButton, QVBoxLayout, QLabel,
    QTextEdit, QHBoxLayout, QFileDialog, QLineEdit, QMessageBox
)


# -----------------------------
# Background worker for mic loop
# -----------------------------
class MicWorker(QThread):
    log = Signal(str)
    finished = Signal()

    def run(self):
        try:
            self.log.emit("Starting voice agent (mic loop). Say: 'Agent R ...'")

            # IMPORTANT: In GUI mode, don't call va.entry() because sys.argv in macOS/Qt
            # can contain extra args and trigger CLI-mode behavior.
            va.STOP_EVENT.clear()
            va.mic_main_loop()

            self.log.emit("mic_main_loop() returned.")
        except Exception as e:
            self.log.emit(f"ERROR: {e}")
            self.log.emit(traceback.format_exc())
        finally:
            self.finished.emit()


# -----------------------------
# Main UI
# -----------------------------
class AgentApp(QWidget):
    def __init__(self):
        super().__init__()

        self.setWindowTitle("Agent R")
        self.setGeometry(200, 200, 760, 520)

        self.worker: MicWorker | None = None

        layout = QVBoxLayout()

        # Status
        self.status = QLabel("Status: Ready")
        layout.addWidget(self.status)

        # Row: Choose video / set Desktop name
        row1 = QHBoxLayout()

        self.choose_btn = QPushButton("Choose Video…")
        self.choose_btn.clicked.connect(self.choose_video)
        row1.addWidget(self.choose_btn)

        self.desktop_name = QLineEdit()
        self.desktop_name.setPlaceholderText("Desktop filename (e.g. test or test.mp4)")
        self.desktop_name.setText("test")
        row1.addWidget(self.desktop_name)

        self.load_desktop_btn = QPushButton("Load from Desktop")
        self.load_desktop_btn.clicked.connect(self.load_from_desktop)
        row1.addWidget(self.load_desktop_btn)

        layout.addLayout(row1)

        # Row: actions
        row2 = QHBoxLayout()

        self.play_btn = QPushButton("Play / Preview")
        self.play_btn.clicked.connect(self.play_preview)
        row2.addWidget(self.play_btn)

        self.play_final_btn = QPushButton("Play Final")
        self.play_final_btn.clicked.connect(self.play_final)
        row2.addWidget(self.play_final_btn)

        self.cut_seconds = QLineEdit()
        self.cut_seconds.setPlaceholderText("Cut seconds")
        self.cut_seconds.setText("5")
        self.cut_seconds.setFixedWidth(100)
        row2.addWidget(self.cut_seconds)

        self.cut_btn = QPushButton("Cut Next")
        self.cut_btn.clicked.connect(self.cut_next)
        row2.addWidget(self.cut_btn)

        self.add_music_btn = QPushButton("Add Music")
        self.add_music_btn.clicked.connect(self.add_music)
        row2.addWidget(self.add_music_btn)

        self.status_btn = QPushButton("Show Status")
        self.status_btn.clicked.connect(self.show_status)
        row2.addWidget(self.status_btn)

        layout.addLayout(row2)

        # Row: mic controls
        row3 = QHBoxLayout()

        self.start_mic_btn = QPushButton("Start Mic Listening")
        self.start_mic_btn.clicked.connect(self.start_mic)
        row3.addWidget(self.start_mic_btn)

        self.stop_mic_btn = QPushButton("Stop Mic (Force)")
        self.stop_mic_btn.setEnabled(False)
        self.stop_mic_btn.clicked.connect(self.stop_mic)
        row3.addWidget(self.stop_mic_btn)

        self.test_btn = QPushButton("Test: open test then play")
        self.test_btn.clicked.connect(self.test_open_play)
        row3.addWidget(self.test_btn)

        layout.addLayout(row3)

        # Logs
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        layout.addWidget(self.log)

        self.setLayout(layout)

        # Dark style
        self.setStyleSheet("""
            QWidget { background: #121212; color: #EAEAEA; font-family: Arial; }
            QLabel { font-size: 14px; }
            QTextEdit { background: #1E1E1E; border: 1px solid #2A2A2A; border-radius: 10px; padding: 8px; }
            QLineEdit { background: #1E1E1E; border: 1px solid #2A2A2A; border-radius: 10px; padding: 8px; }
            QPushButton { background: #2A2A2A; border: 1px solid #333; border-radius: 10px; padding: 10px; font-weight: 600; }
            QPushButton:hover { background: #333; }
            QPushButton:disabled { color: #777; background: #1F1F1F; border: 1px solid #2A2A2A; }
        """)

        # Pre-load model lazily only when needed, but you can warm it up:
        self.append_log("Tip: Use 'Test' first to confirm ffplay opens a window.")

    # -----------------------------
    # Helpers
    # -----------------------------
    def append_log(self, msg: str):
        self.log.append(msg)

    def error_box(self, msg: str):
        QMessageBox.critical(self, "Agent R Error", msg)

    def info_box(self, msg: str):
        QMessageBox.information(self, "Agent R", msg)

    def ensure_loaded_video(self):
        if not va.state.get("video"):
            self.info_box("No video loaded yet. Choose a video or load from Desktop.")
            return False
        return True

    # -----------------------------
    # Video actions
    # -----------------------------
    def choose_video(self):
        desktop = str(Path.home() / "Desktop")
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose a video",
            desktop,
            "Video Files (*.mp4 *.mov *.m4v);;All Files (*)"
        )
        if not path:
            return

        va.state["video"] = Path(path)
        va.state["cursor"] = 0.0
        va.state["segments"] = []
        va.state["final"] = None

        self.status.setText("Status: Video loaded")
        self.append_log(f"Loaded: {path}")

    def load_from_desktop(self):
        name = self.desktop_name.text().strip()
        if not name:
            self.info_box("Type a Desktop filename like: test or test.mp4")
            return

        p = va.find_desktop_video(name)
        if not p:
            self.error_box(f"Not found on Desktop: {name}\nExpected: ~/Desktop/{name} or ~/Desktop/{name}.mp4")
            return

        va.state["video"] = p
        va.state["cursor"] = 0.0
        va.state["segments"] = []
        va.state["final"] = None

        self.status.setText("Status: Video loaded")
        self.append_log(f"Loaded from Desktop: {p}")

    def play_preview(self):
        if not self.ensure_loaded_video():
            return
        self.append_log("Play/Preview from cursor...")
        try:
            va.preview_from_cursor()
        except Exception as e:
            self.error_box(str(e))

    def play_final(self):
        self.append_log("Play Final (or compilation)...")
        try:
            va.parse_and_execute("agent r play final")
        except Exception as e:
            self.error_box(str(e))

    def cut_next(self):
        if not self.ensure_loaded_video():
            return

        try:
            sec = float(self.cut_seconds.text().strip())
        except Exception:
            self.error_box("Cut seconds must be a number (e.g. 5).")
            return

        self.append_log(f"Cut next {sec:.0f}s...")
        try:
            seg = va.cut_next(sec)
            self.append_log(f"Created segment: {seg} | cursor={va.state['cursor']:.1f}s")
        except Exception as e:
            self.error_box(str(e))

    def add_music(self):
        self.append_log("Add music...")
        try:
            va.parse_and_execute("agent r add music")
            self.append_log("Music added (check final file in ~/AgentWork).")
        except Exception as e:
            self.error_box(str(e))

    def show_status(self):
        v = va.state.get("video")
        cur = va.state.get("cursor")
        segs = len(va.state.get("segments") or [])
        fin = va.state.get("final")
        self.append_log(f"STATUS: video={v} | cursor={cur} | segments={segs} | final={fin}")

    def test_open_play(self):
        # uses your Desktop name field
        name = self.desktop_name.text().strip() or "test"
        cmd = f"agent r open file {name} then play"
        self.append_log("TEST CMD: " + cmd)
        try:
            # your voice_agent gates on wake word; this includes it
            va.parse_and_execute(cmd.lower())
        except Exception as e:
            self.error_box(str(e))

    # -----------------------------
    # Mic controls (no edits to voice_agent)
    # -----------------------------
    def start_mic(self):
        if self.worker and self.worker.isRunning():
            self.append_log("Mic already running.")
            return
        va.STOP_EVENT.clear()

        self.append_log("Starting mic listening in background...")
        self.status.setText("Status: 🎤 Listening...")
        self.start_mic_btn.setEnabled(False)
        self.stop_mic_btn.setEnabled(True)

        self.worker = MicWorker()
        self.worker.log.connect(self.append_log)
        self.worker.finished.connect(self.mic_finished)
        self.worker.start()

    def stop_mic(self):
        if self.worker and self.worker.isRunning():
            self.append_log("Stopping mic loop cleanly...")
            va.STOP_EVENT.set()  # ✅ signal voice_agent to stop

        # Wait briefly for a clean exit
            self.worker.wait(3000)

            if self.worker.isRunning():
                self.append_log("Mic thread did not exit in time. (Still running)")
            else:
                self.append_log("Mic loop stopped cleanly.")
        else:
            self.append_log("Mic is not running.")

        self.mic_finished()
   

    def mic_finished(self):
        self.status.setText("Status: Ready")
        self.start_mic_btn.setEnabled(True)
        self.stop_mic_btn.setEnabled(False)
        self.append_log("Mic loop stopped.")


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = AgentApp()
    win.show()
    sys.exit(app.exec())
