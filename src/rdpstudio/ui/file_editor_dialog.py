"""In-app text file editor & viewer with direct SFTP save-and-upload."""

from __future__ import annotations

import html
import uuid
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtGui import QFont, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from .theme import palette
from .widgets import format_bytes, toast


class FileEditorDialog(QDialog):
    """In-app monospaced text editor for local and remote files."""

    saveRequested = Signal(str, bytes)  # remote_path, utf8_content_bytes

    def __init__(
        self,
        file_path: str,
        initial_content: bytes | str = b"",
        is_remote: bool = True,
        on_save: Callable[..., object] | None = None,
        parent=None,
        save_async: bool = False,
    ) -> None:
        super().__init__(parent)
        self.file_path = file_path
        self.is_remote = is_remote
        self.on_save = on_save
        self.save_async = bool(save_async)
        self._dirty = False
        self._edit_revision = 0
        self._pending_save_id: str | None = None
        self._pending_revision: int | None = None
        self._pending_size = 0

        filename = Path(file_path).name or "Untitled"
        self.setWindowTitle(f"{'Remote' if is_remote else 'Local'} File — {filename}")
        self.resize(880, 600)
        self.setMinimumSize(600, 400)

        pal = palette()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)

        # Header bar
        header = QHBoxLayout()
        header.setSpacing(10)

        file_icon = QLabel("📄")
        file_icon.setStyleSheet("font-size: 16px;")
        header.addWidget(file_icon)

        path_lbl = QLabel(f"<b>{html.escape(str(filename))}</b>  <span style='color: {pal['fg_dim']}; font-size: 11px;'>({html.escape(str(file_path))})</span>")
        header.addWidget(path_lbl, 1)

        self.lbl_status = QLabel("")
        self.lbl_status.setObjectName("caption")
        header.addWidget(self.lbl_status)

        layout.addLayout(header)

        # Toolbar
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        self.btn_save = QPushButton("💾 Save & Upload" if is_remote else "💾 Save")
        self.btn_save.setObjectName("primary")
        self.btn_save.setToolTip("Save changes and upload to server (Ctrl+S)")
        self.btn_save.setShortcut(QKeySequence("Ctrl+S"))
        self.btn_save.clicked.connect(self._on_save_clicked)
        toolbar.addWidget(self.btn_save)

        self.chk_wrap = QCheckBox("Word Wrap")
        self.chk_wrap.setChecked(False)
        self.chk_wrap.toggled.connect(self._toggle_wrap)
        toolbar.addWidget(self.chk_wrap)

        toolbar.addSpacing(10)

        self.find_input = QLineEdit()
        self.find_input.setPlaceholderText("Find in file… (Enter/F3)")
        self.find_input.setObjectName("search")
        self.find_input.setClearButtonEnabled(True)
        self.find_input.setMaximumWidth(220)
        self.find_input.returnPressed.connect(self._find_next)
        toolbar.addWidget(self.find_input)

        btn_find_next = QPushButton("▼")
        btn_find_next.setObjectName("subtle")
        btn_find_next.setFixedWidth(30)
        btn_find_next.clicked.connect(self._find_next)
        toolbar.addWidget(btn_find_next)

        toolbar.addStretch(1)

        btn_close = QPushButton("Close")
        btn_close.setObjectName("subtle")
        btn_close.clicked.connect(self.close)
        toolbar.addWidget(btn_close)

        layout.addLayout(toolbar)

        # Editor area
        self.editor = QPlainTextEdit()
        mono_font = QFont("JetBrains Mono")
        mono_font.setStyleHint(QFont.StyleHint.Monospace)
        mono_font.setPointSize(11)
        self.editor.setFont(mono_font)
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setTabStopDistance(self.editor.fontMetrics().horizontalAdvance(" ") * 4)

        if isinstance(initial_content, bytes):
            try:
                text = initial_content.decode("utf-8")
            except UnicodeDecodeError:
                text = initial_content.decode("latin1", "replace")
        else:
            text = initial_content

        self.editor.setPlainText(text)
        self.editor.textChanged.connect(self._on_content_modified)
        self.editor.cursorPositionChanged.connect(self._update_cursor_info)
        layout.addWidget(self.editor, 1)

        # Footer
        footer = QHBoxLayout()
        self.lbl_cursor = QLabel("Ln 1, Col 1")
        self.lbl_cursor.setObjectName("caption")
        self.lbl_size = QLabel(f"Size: {format_bytes(len(text.encode('utf-8')))}")
        self.lbl_size.setObjectName("caption")
        footer.addWidget(self.lbl_cursor)
        footer.addSpacing(16)
        footer.addWidget(self.lbl_size)
        footer.addStretch(1)
        layout.addLayout(footer)

    def _toggle_wrap(self, enabled: bool) -> None:
        mode = QPlainTextEdit.LineWrapMode.WidgetWidth if enabled else QPlainTextEdit.LineWrapMode.NoWrap
        self.editor.setLineWrapMode(mode)

    def _update_cursor_info(self) -> None:
        if not self.editor.isVisible():
            return
        cursor = self.editor.textCursor()
        line = cursor.blockNumber() + 1
        col = cursor.columnNumber() + 1
        self.lbl_cursor.setText(f"Ln {line}, Col {col}")

    def _on_content_modified(self) -> None:
        self._edit_revision += 1
        self._dirty = True
        if self._pending_save_id:
            self.lbl_status.setText("● Modified · upload in progress")
        else:
            self.lbl_status.setText("● Modified (unsaved)")
        self.lbl_size.setText(
            f"Size: {format_bytes(len(self.editor.toPlainText().encode('utf-8')))}"
        )

    def _on_save_clicked(self) -> None:
        if self._pending_save_id:
            return
        text = self.editor.toPlainText()
        raw = text.encode("utf-8")
        self.lbl_status.setText("Saving…")
        if self.save_async:
            if self.on_save is None:
                self.lbl_status.setText("✕ Save failed: no upload handler")
                return
            request_id = uuid.uuid4().hex
            self._pending_save_id = request_id
            self._pending_revision = self._edit_revision
            self._pending_size = len(raw)
            self.btn_save.setEnabled(False)
            self.lbl_status.setText("Uploading…")
            try:
                self.on_save(self.file_path, raw, request_id)
            except Exception as exc:  # noqa: BLE001 — preserve the dirty buffer
                self.save_completed(request_id, False, str(exc))
            return
        if self.on_save:
            try:
                self.on_save(self.file_path, raw)
                self._dirty = False
                self.lbl_status.setText("✓ Saved & Uploaded")
                self.lbl_size.setText(f"Size: {format_bytes(len(raw))}")
                toast(self, f"Saved {Path(self.file_path).name}", "good")
            except Exception as exc:
                self.lbl_status.setText("✕ Save failed")
                toast(self, f"Save failed: {exc}", "bad")
        else:
            self.saveRequested.emit(self.file_path, raw)
            self._dirty = False
            self.lbl_status.setText("✓ Saved")
            toast(self, f"Saved {Path(self.file_path).name}", "good")

    def save_completed(self, request_id: str, ok: bool, message: str = "") -> bool:
        """Apply the server's acknowledgement for the current save request.

        A late or duplicate response cannot mark a newer edit as saved. The
        caller owns transport correlation; this method owns editor state.
        """
        if request_id != self._pending_save_id:
            return False
        submitted_revision = self._pending_revision
        submitted_size = self._pending_size
        self._pending_save_id = None
        self._pending_revision = None
        self._pending_size = 0
        self.btn_save.setEnabled(True)
        if not ok:
            self._dirty = True
            self.lbl_status.setText(f"✕ Upload failed: {message or 'unknown error'}")
            return True
        self.lbl_size.setText(f"Size: {format_bytes(submitted_size)}")
        if self._edit_revision == submitted_revision:
            self._dirty = False
            self.lbl_status.setText("✓ Saved & Uploaded")
        else:
            self._dirty = True
            self.lbl_status.setText("✓ Previous version uploaded · newer edits remain unsaved")
        return True

    def _find_next(self) -> None:
        query = self.find_input.text()
        if not query:
            return
        found = self.editor.find(query)
        if not found:
            # Wrap around to start of document
            cursor = self.editor.textCursor()
            cursor.movePosition(cursor.MoveOperation.Start)
            self.editor.setTextCursor(cursor)
            self.editor.find(query)
