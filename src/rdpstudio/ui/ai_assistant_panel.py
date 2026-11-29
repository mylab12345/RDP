"""Optional AI Terminal Assistant panel (non-blocking, OpenAI-compatible)."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..tools.ai_assistant import (
    AIAssistantError,
    AIProviderConfig,
    ask_ai,
)


class _AIWorker(QThread):
    finished_reply = Signal(str)
    failed = Signal(str)

    def __init__(self, query: str, config: AIProviderConfig, parent=None) -> None:
        super().__init__(parent)
        self._query = query
        self._config = config

    def run(self) -> None:
        try:
            reply = ask_ai(self._query, self._config)
            self.finished_reply.emit(reply)
        except AIAssistantError as exc:
            self.failed.emit(str(exc))


class AIAssistantPanel(QWidget):
    """Self-contained AI assistant widget for terminal command help."""

    insert_requested = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._worker: _AIWorker | None = None
        cfg = AIProviderConfig.from_env()

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self._endpoint = QLineEdit(cfg.endpoint)
        self._model = QLineEdit(cfg.model)
        self._api_key = QLineEdit(cfg.api_key)
        self._api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._api_key.setPlaceholderText("Optional for local endpoints (e.g. Ollama)")
        form.addRow("Endpoint:", self._endpoint)
        form.addRow("Model:", self._model)
        form.addRow("API Key:", self._api_key)
        layout.addLayout(form)

        layout.addWidget(QLabel("Ask AI:"))
        self._prompt = QPlainTextEdit()
        self._prompt.setPlaceholderText("e.g. Find all .log files larger than 50MB")
        self._prompt.setMaximumHeight(90)
        layout.addWidget(self._prompt)

        btn_row = QHBoxLayout()
        self._ask_btn = QPushButton("Ask")
        self._ask_btn.clicked.connect(self._on_ask)
        self._insert_btn = QPushButton("Insert to Terminal")
        self._insert_btn.setEnabled(False)
        self._insert_btn.clicked.connect(self._on_insert)
        btn_row.addWidget(self._ask_btn)
        btn_row.addWidget(self._insert_btn)
        layout.addLayout(btn_row)

        self._output = QPlainTextEdit()
        self._output.setReadOnly(True)
        layout.addWidget(self._output)

    def _on_ask(self) -> None:
        query = self._prompt.toPlainText().strip()
        if not query or (self._worker is not None and self._worker.isRunning()):
            return
        cfg = AIProviderConfig(
            endpoint=self._endpoint.text().strip(),
            model=self._model.text().strip(),
            api_key=self._api_key.text().strip(),
        )
        self._ask_btn.setEnabled(False)
        self._output.setPlainText("Thinking...")
        self._worker = _AIWorker(query, cfg, self)
        self._worker.finished_reply.connect(self._on_reply)
        self._worker.failed.connect(self._on_error)
        self._worker.start()

    def _on_reply(self, text: str) -> None:
        self._ask_btn.setEnabled(True)
        self._insert_btn.setEnabled(bool(text.strip()))
        self._output.setPlainText(text)

    def _on_error(self, message: str) -> None:
        self._ask_btn.setEnabled(True)
        self._insert_btn.setEnabled(False)
        self._output.setPlainText(f"Error: {message}")

    def _on_insert(self) -> None:
        text = self._output.toPlainText().strip()
        if text:
            self.insert_requested.emit(text)
