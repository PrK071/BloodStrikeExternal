# Python | tests/test_memory_adapters.py | mocked adapters, no driver or syscall DLL execution.
import ctypes
from ctypes import wintypes
import os
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ExternalCore import km_memory as km
from ExternalCore import ntll_memory as nt
from ExternalCore import syscall_memory as sc
from ExternalCore.memory import MemoryReadError


class SharedSectionFixture:
    def __init__(self):
        self.buffer = ctypes.create_string_buffer(km.SHARED_SIZE)
        self.base = ctypes.addressof(self.buffer)
        self.shared = km.KM_SHARED.from_buffer(self.buffer)
        self.requests = []
        self.written = b""
        self.path = "C:\\fixture.exe\0".encode("utf-16-le")
        self.map_status = 0
        self.view_size = km.SHARED_SIZE
        self.delay_command_clear = False
        self.completions = 0
        self.api = SimpleNamespace(
            NtOpenSection=Mock(side_effect=self.open),
            NtMapViewOfSection=Mock(side_effect=self.map),
            NtUnmapViewOfSection=Mock(return_value=0),
            NtClose=Mock(return_value=0))
        self.kernel32 = SimpleNamespace(
            GetCurrentProcess=Mock(return_value=ctypes.c_void_p(-1).value))

    def open(self, output, access, attributes):
        attributes = ctypes.cast(attributes, ctypes.POINTER(km._OBJECT_ATTRIBUTES)).contents
        if attributes.ObjectName.contents.Buffer != km.SECTION_NAME:
            raise AssertionError("incorrect shared section name")
        ctypes.cast(output, ctypes.POINTER(wintypes.HANDLE))[0] = 123
        return 0

    def map(self, section, process, output, zero_bits, commit, offset, size, *args):
        if self.map_status == 0:
            ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p))[0] = self.base
            ctypes.cast(size, ctypes.POINTER(ctypes.c_size_t))[0] = self.view_size
        return self.map_status

    def complete(self, delay):
        self.completions += 1
        if self.shared.Status != km.STATUS_BUSY:
            self.shared.Command = 0
            return
        command, address, size = self.shared.Command, self.shared.Address, self.shared.Size
        self.requests.append((command, address, size))
        data = self.base + km.DATA_OFFSET
        if command == km.CMD_READ:
            value = b"A" if address == 0x10000 else b"B"
            ctypes.memmove(data, value * size, size)
        elif command == km.CMD_WRITE:
            self.written = ctypes.string_at(data, size)
        elif command == km.CMD_IMAGE_PATH:
            ctypes.memmove(data, self.path, len(self.path))
        else:
            raise AssertionError("unexpected fixture command")
        self.shared.Status = km.STATUS_DONE
        if not self.delay_command_clear:
            self.shared.Command = 0


@unittest.skipUnless(os.name == "nt" and ctypes.sizeof(ctypes.c_void_p) == 8,
                     "Windows x64 ctypes layout")
class KernelMemoryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = SharedSectionFixture()
        for replacement in (
            patch.object(km.KernelProcessMemory, "_protocol_fault", None),
            patch.object(km, "_ntdll", return_value=self.fixture.api),
            patch.object(km.ctypes, "WinDLL", return_value=self.fixture.kernel32),
            patch.object(km.time, "sleep", side_effect=self.fixture.complete),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)
        self.reader = self.open_reader()

    def open_reader(self):
        reader = km.KernelProcessMemory(123)
        self.addCleanup(reader.close)
        return reader

    def test_constructor_reaches_mapping_with_a_typed_object_name(self):
        self.fixture.api.NtOpenSection.assert_called_once()
        self.fixture.api.NtMapViewOfSection.assert_called_once()
        self.assertEqual(self.reader.read(0x10000, 4), b"AAAA")
        self.reader.write(0x10000, b"fixture")
        self.assertEqual(self.fixture.written, b"fixture")

    def test_payload_at_capacity_is_accepted(self):
        self.assertEqual(len(self.reader.read(0x10000, km.DATA_CAPACITY)), km.DATA_CAPACITY)
        payload = b"x" * km.DATA_CAPACITY
        self.reader.write(0x10000, payload)
        self.assertEqual(self.fixture.written, payload)

    def test_oversized_payload_is_rejected_before_copy_or_publication(self):
        self.fixture.shared.Command = 37
        with patch.object(km.ctypes, "memmove") as copy:
            for size in (km.DATA_CAPACITY + 1, 16 * 1024 * 1024):
                with self.subTest(size=size):
                    with self.assertRaisesRegex(ValueError, "capacity"):
                        self.reader.read(0x10000, size)
                    with self.assertRaisesRegex(ValueError, "capacity"):
                        self.reader.write(0x10000, b"x" * size)
            copy.assert_not_called()
        self.assertEqual(self.fixture.shared.Command, 37)
        self.assertEqual(self.fixture.requests, [])

    def test_empty_operations_do_not_publish_a_command(self):
        self.assertEqual(self.reader.read(0x10000, 0), b"")
        self.reader.write(0x10000, b"")
        self.assertEqual(self.fixture.requests, [])

    def test_next_request_waits_for_command_to_clear(self):
        self.fixture.delay_command_clear = True
        self.assertEqual(self.reader.read(0x10000, 4), b"AAAA")
        self.assertEqual(self.fixture.completions, 2)
        self.assertEqual(self.fixture.shared.Command, 0)
        self.assertEqual(self.reader.read(0x10004, 4), b"BBBB")
        self.assertEqual(self.fixture.requests,
                         [(km.CMD_READ, 0x10000, 4), (km.CMD_READ, 0x10004, 4)])

    def test_pending_command_is_left_untouched(self):
        self.fixture.shared.Command = km.CMD_WRITE
        self.fixture.shared.Pid = 456
        self.fixture.shared.Address = 0x20000
        self.fixture.shared.Size = 32
        with self.assertRaisesRegex(MemoryReadError, "pending command"):
            self.reader.read(0x10000, 4)
        self.assertEqual((self.fixture.shared.Command, self.fixture.shared.Pid,
                          self.fixture.shared.Address, self.fixture.shared.Size),
                         (km.CMD_WRITE, 456, 0x20000, 32))
        self.assertEqual(self.fixture.requests, [])

    def test_timeout_blocks_later_requests_from_other_instances(self):
        other = self.open_reader()
        with patch.object(km.time, "perf_counter", side_effect=[0, 6]), \
             patch.object(km.time, "sleep", return_value=None):
            with self.assertRaisesRegex(MemoryReadError, "timed out"):
                self.reader.read(0x10000, 4)
        with self.assertRaisesRegex(MemoryReadError, "restart the client process"):
            other.read(0x10004, 4)
        self.assertEqual(self.fixture.shared.Command, km.CMD_READ)
        self.assertEqual(self.fixture.requests, [])

    def test_mapping_failure_closes_the_section_handle(self):
        self.fixture.map_status = -1
        with self.assertRaisesRegex(MemoryReadError, "failed to map"):
            km.KernelProcessMemory(456)
        self.fixture.api.NtClose.assert_called_once()
        self.fixture.api.NtUnmapViewOfSection.assert_not_called()

    def test_undersized_view_is_unmapped_and_its_handle_closed(self):
        self.fixture.view_size = km.SHARED_SIZE - 4096
        with self.assertRaisesRegex(MemoryReadError, "smaller"):
            km.KernelProcessMemory(456)
        self.fixture.api.NtUnmapViewOfSection.assert_called_once()
        self.fixture.api.NtClose.assert_called_once()

    def test_close_invalidates_all_access_and_releases_resources_once(self):
        self.reader.close()
        self.reader.close()
        self.fixture.api.NtUnmapViewOfSection.assert_called_once()
        self.fixture.api.NtClose.assert_called_once()
        self.assertIsNone(self.reader._shared)
        self.assertIsNone(self.reader._data)
        self.assertFalse(self.reader._section)
        for operation in (
            lambda: self.reader.read(0x10000, 4),
            lambda: self.reader.read(0x10000, 0),
            lambda: self.reader.write(0x10000, b"x"),
            lambda: self.reader.write(0x10000, b""),
            lambda: self.reader.image_path,
            self.reader.__enter__,
        ):
            with self.subTest(operation=operation), self.assertRaisesRegex(MemoryReadError, "closed"):
                operation()

    def test_failed_unmap_can_be_retried_without_allowing_more_reads(self):
        self.fixture.api.NtUnmapViewOfSection.return_value = -1
        try:
            with self.assertRaisesRegex(MemoryReadError, "unmap"):
                self.reader.close()
            with self.assertRaisesRegex(MemoryReadError, "closed"):
                self.reader.read(0x10000, 4)
            self.fixture.api.NtClose.assert_not_called()
        finally:
            self.fixture.api.NtUnmapViewOfSection.return_value = 0
        self.reader.close()
        self.assertEqual(self.fixture.api.NtUnmapViewOfSection.call_count, 2)
        self.fixture.api.NtClose.assert_called_once()

    def test_failed_handle_close_retries_without_unmapping_twice(self):
        self.fixture.api.NtClose.return_value = -1
        try:
            with self.assertRaisesRegex(MemoryReadError, "close shared section"):
                self.reader.close()
        finally:
            self.fixture.api.NtClose.return_value = 0
        self.reader.close()
        self.fixture.api.NtUnmapViewOfSection.assert_called_once()
        self.assertEqual(self.fixture.api.NtClose.call_count, 2)

    def test_image_path_is_bounded_and_terminated(self):
        self.assertEqual(self.reader.image_path, "C:\\fixture.exe")
        self.fixture.path = b"A\0" * (km.DATA_CAPACITY // 2)
        with self.assertRaisesRegex(MemoryReadError, "terminator"):
            _ = self.reader.image_path

    def test_response_copy_serializes_other_views_and_close(self):
        other = self.open_reader()
        completed, release, second_started, second_done = (threading.Event() for _ in range(4))
        results, errors = {}, []
        original = self.reader._run

        def pause_after_completion(*args):
            original(*args)
            completed.set()
            if not release.wait(timeout=5):
                raise TimeoutError("response consumption gate")

        def first_read():
            try:
                results["first"] = self.reader.read(0x10000, 4)
            except BaseException as exc:
                errors.append(exc)

        def second_read():
            second_started.set()
            try:
                results["second"] = other.read(0x10004, 4)
                other.close()
            except BaseException as exc:
                errors.append(exc)
            finally:
                second_done.set()

        self.reader._run = pause_after_completion
        first = threading.Thread(target=first_read)
        second = threading.Thread(target=second_read)
        first.start()
        try:
            self.assertTrue(completed.wait(timeout=5))
            second.start()
            self.assertTrue(second_started.wait(timeout=5))
            self.assertFalse(second_done.wait(timeout=0.1), "response overwritten before consumption")
        finally:
            release.set()
            first.join(timeout=5)
            if second.ident is not None:
                second.join(timeout=5)
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, {"first": b"AAAA", "second": b"BBBB"})

    def test_close_waits_until_the_response_has_been_copied(self):
        entered, release, closing, closed = (threading.Event() for _ in range(4))
        results, errors = [], []
        original = ctypes.string_at

        def consume(*args):
            entered.set()
            if not release.wait(timeout=5):
                raise TimeoutError("response copy gate")
            return original(*args)

        def read():
            try:
                results.append(self.reader.read(0x10000, 4))
            except BaseException as exc:
                errors.append(exc)

        def close():
            closing.set()
            try:
                self.reader.close()
            except BaseException as exc:
                errors.append(exc)
            finally:
                closed.set()

        reading = threading.Thread(target=read)
        finishing = threading.Thread(target=close)
        with patch.object(km.ctypes, "string_at", side_effect=consume):
            reading.start()
            try:
                self.assertTrue(entered.wait(timeout=5))
                finishing.start()
                self.assertTrue(closing.wait(timeout=5))
                self.assertFalse(closed.wait(timeout=0.1), "view unmapped before response consumption")
            finally:
                release.set()
                reading.join(timeout=5)
                if finishing.ident is not None:
                    finishing.join(timeout=5)
        self.assertFalse(reading.is_alive())
        self.assertFalse(finishing.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results, [b"AAAA"])
        self.assertTrue(closed.is_set())


class ProcessAccessTests(unittest.TestCase):
    def test_syscall_adapter_requests_only_read_access_by_default(self):
        dll = SimpleNamespace(sc_open_process=Mock(return_value=123), sc_close=Mock(), sc_write=Mock())
        with patch.object(sc, "_load_dll", return_value=dll):
            with sc.SyscallProcessMemory(456) as reader:
                dll.sc_open_process.assert_called_once_with(0x1010, 456)
                for data in (b"x", b""):
                    with self.assertRaisesRegex(PermissionError, "writable=True"):
                        reader.write(0x10000, data)
                dll.sc_write.assert_not_called()

    def test_syscall_write_access_is_explicit(self):
        dll = SimpleNamespace(sc_open_process=Mock(return_value=123), sc_close=Mock(),
                              sc_write=Mock(return_value=0))
        with patch.object(sc, "_load_dll", return_value=dll):
            with sc.SyscallProcessMemory(456, writable=True) as reader:
                dll.sc_open_process.assert_called_once_with(0x1038, 456)
                reader.write(0x10000, b"x")
                dll.sc_write.assert_called_once()

    def test_nt_adapter_access_rights_and_explicit_writes(self):
        def opened(output, access, attributes, client):
            ctypes.cast(output, ctypes.POINTER(wintypes.HANDLE))[0] = 123
            return 0

        def written(handle, address, data, size, count):
            ctypes.cast(count, ctypes.POINTER(ctypes.c_size_t))[0] = size
            return 0

        for writable, expected in ((False, 0x1010), (True, 0x1038)):
            with self.subTest(writable=writable):
                api = SimpleNamespace(NtOpenProcess=Mock(side_effect=opened),
                                      NtClose=Mock(), NtWriteVirtualMemory=Mock(side_effect=written))
                with patch.object(nt, "_ntdll", return_value=api):
                    with nt.NtProcessMemory(456, writable=writable) as reader:
                        self.assertEqual(api.NtOpenProcess.call_args.args[1], expected)
                        if writable:
                            reader.write(0x10000, b"x")
                            api.NtWriteVirtualMemory.assert_called_once()
                        else:
                            with self.assertRaisesRegex(PermissionError, "writable=True"):
                                reader.write(0x10000, b"x")
                            api.NtWriteVirtualMemory.assert_not_called()

    def test_closed_process_adapters_reject_empty_operations(self):
        dll = SimpleNamespace(sc_open_process=Mock(return_value=123), sc_close=Mock())

        def opened(output, *args):
            ctypes.cast(output, ctypes.POINTER(wintypes.HANDLE))[0] = 123
            return 0

        api = SimpleNamespace(NtOpenProcess=Mock(side_effect=opened), NtClose=Mock())
        with patch.object(sc, "_load_dll", return_value=dll), patch.object(nt, "_ntdll", return_value=api):
            for adapter in (sc.SyscallProcessMemory, nt.NtProcessMemory):
                reader = adapter(456, writable=True)
                reader.close()
                for operation in (lambda: reader.read(0x10000, 0), lambda: reader.write(0x10000, b"")):
                    with self.subTest(adapter=adapter), self.assertRaisesRegex(MemoryReadError, "closed"):
                        operation()

    def test_write_access_flag_is_validated_before_loading_native_code(self):
        with patch.object(sc, "_load_dll") as dll, patch.object(nt, "_ntdll") as api:
            for adapter in (sc.SyscallProcessMemory, nt.NtProcessMemory):
                with self.subTest(adapter=adapter), self.assertRaisesRegex(TypeError, "writable"):
                    adapter(456, writable=1)
            dll.assert_not_called()
            api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
