import sys
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from listener import inject


class PasteGuardTests(unittest.TestCase):
    def test_changed_target_does_not_send_paste(self):
        with patch.object(inject, "_wait_modifiers_released", return_value=True), \
             patch.object(inject, "_target_is_active", return_value=False), \
             patch.object(inject, "_send_paste") as send:
            self.assertFalse(inject.paste_text("speech", (1, 2, 3)))
        send.assert_not_called()

    def test_target_is_checked_again_after_staging_clipboard(self):
        with patch.object(inject.time, "sleep"), \
             patch.object(inject, "_target_is_active", return_value=False), \
             patch.object(inject, "_send_paste") as send:
            self.assertFalse(inject._paste_if_unchanged((1,), lambda: 10, 10))
        send.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "Windows clipboard API")
class WindowsClipboardTests(unittest.TestCase):
    def setUp(self):
        self.previous = {13: b"old"}
        self.clipboard = Mock(
            CF_UNICODETEXT=13,
            snapshot_text=Mock(return_value=self.previous),
            owner_window=Mock(return_value=nullcontext(5)),
            locked=Mock(side_effect=lambda hwnd: nullcontext()),
            sequence=Mock(return_value=10),
            owns_clipboard=Mock(return_value=True),
        )
        self.enterContext(patch.object(inject, "_win_clipboard", self.clipboard))
        self.enterContext(patch.object(inject.time, "sleep"))
        self.enterContext(patch.object(inject, "_target_is_active", return_value=True))
        self.enterContext(patch.object(inject, "_modifiers_down", return_value=False))
        self.send = self.enterContext(patch.object(inject, "_send_paste"))

    def test_key_failure_restores_clipboard(self):
        self.send.side_effect = RuntimeError("send failure")
        with self.assertRaises(RuntimeError):
            inject._paste_windows("speech", (1,))
        self.clipboard.replace.assert_called_with(self.previous)
        self.assertEqual(self.clipboard.replace.call_count, 2)

    def test_copy_after_pasting_is_preserved(self):
        def copy_something_else():
            self.clipboard.sequence.return_value = 11
            self.clipboard.owns_clipboard.return_value = False

        self.send.side_effect = copy_something_else
        self.assertTrue(inject._paste_windows("speech", (1,)))
        self.assertEqual(self.clipboard.replace.call_count, 1)

    def test_nontext_clipboard_is_never_replaced(self):
        self.clipboard.snapshot_text.return_value = None
        with patch.object(inject.keyboard, "write") as write:
            self.assertTrue(inject._paste_windows("speech", (1,)))
        write.assert_called_once_with("speech")
        self.clipboard.replace.assert_not_called()
        self.send.assert_not_called()

    def test_windows_console_uses_direct_input(self):
        def read_class(hwnd, buf, length):
            buf.value = "ConsoleWindowClass"

        with patch.object(inject, "_wait_modifiers_released", return_value=True), \
             patch.object(inject._user32, "GetClassNameW", side_effect=read_class), \
             patch.object(inject.keyboard, "write") as write:
            self.assertTrue(inject.paste_text("speech", (1,)))
        write.assert_called_once_with("speech")
        self.clipboard.owner_window.assert_not_called()


@unittest.skipUnless(sys.platform == "darwin", "macOS pasteboard API")
class MacClipboardTests(unittest.TestCase):
    def setUp(self):
        self.item = Mock()
        self.item.types.return_value = [inject.NSPasteboardTypeString]
        self.board = Mock()
        self.board.pasteboardItems.return_value = [self.item]
        self.board.changeCount.side_effect = [5, 5, 6, 6]
        self.board.declareTypes_owner_.return_value = 6
        self.enterContext(patch.object(inject, "NSPasteboard", Mock(generalPasteboard=Mock(return_value=self.board))))
        self.enterContext(patch.object(inject, "NSPasteboardItem", Mock()))
        self.enterContext(patch.object(inject, "_target_is_active", return_value=True))
        self.enterContext(patch.object(inject, "_modifiers_down", return_value=False))
        self.enterContext(patch.object(inject.time, "sleep"))
        self.send = self.enterContext(patch.object(inject, "_send_paste"))

    def test_key_failure_restores_clipboard(self):
        self.send.side_effect = RuntimeError("send failure")
        with self.assertRaises(RuntimeError):
            inject._paste_macos("speech", (1,))
        self.board.clearContents.assert_called_once()
        self.board.writeObjects_.assert_called_once()

    def test_new_copy_is_preserved(self):
        self.board.changeCount.side_effect = [5, 5, 6, 7]
        self.assertTrue(inject._paste_macos("speech", (1,)))
        self.board.clearContents.assert_not_called()
        self.board.writeObjects_.assert_not_called()

    def test_nontext_clipboard_is_never_replaced(self):
        self.item.types.return_value = ["public.file-url"]
        with patch.object(inject, "_type_text", return_value=True) as write:
            self.assertTrue(inject._paste_macos("speech", (1,)))
        write.assert_called_once_with("speech", (1,))
        self.board.declareTypes_owner_.assert_not_called()
