import pathlib
import tempfile
import socket
import unittest
from unittest.mock import patch

import termux_bridge_v3 as bridge


class ApkInspectorTests(unittest.TestCase):
    def test_parse_elf64_aarch64_header(self):
        data = bytearray(64)
        data[:4] = b"\x7fELF"
        data[4] = 2
        data[5] = 1
        data[6] = 1
        data[18:20] = (183).to_bytes(2, "little")
        data[54:56] = (56).to_bytes(2, "little")
        result = bridge.parse_elf(bytes(data))
        self.assertEqual(result["class"], "ELF64")
        self.assertEqual(result["machine"], "AArch64")

    def test_parse_elf32_arm_header(self):
        data = bytearray(52)
        data[:4] = b"\x7fELF"
        data[4] = 1
        data[5] = 1
        data[6] = 1
        data[18:20] = (40).to_bytes(2, "little")
        data[42:44] = (32).to_bytes(2, "little")
        result = bridge.parse_elf(bytes(data))
        self.assertEqual(result["class"], "ELF32")
        self.assertEqual(result["machine"], "ARM")

    def test_reject_non_elf(self):
        self.assertEqual(bridge.parse_elf(b"not-an-elf")["format"], "not ELF")

    def test_parse_plain_manifest(self):
        xml = b'''<?xml version="1.0"?><manifest xmlns:android="http://schemas.android.com/apk/res/android" package="org.example.app" android:versionName="7.0.2" android:versionCode="702"><uses-sdk android:minSdkVersion="26" android:targetSdkVersion="35"/></manifest>'''
        result = bridge.parse_manifest(xml)
        self.assertEqual(result["package"], "org.example.app")
        self.assertEqual(result["versionName"], "7.0.2")
        self.assertEqual(result["versionCode"], "702")
        self.assertEqual(result["minSdkVersion"], "26")
        self.assertEqual(result["targetSdkVersion"], "35")

    def test_storage_path_is_scoped_to_download(self):
        with tempfile.TemporaryDirectory() as temp:
            home = pathlib.Path(temp)
            download = home / "storage" / "shared" / "Download"
            download.mkdir(parents=True)
            apk = download / "sample.apk"
            apk.write_bytes(b"PK")
            with patch.object(pathlib.Path, "home", return_value=home):
                self.assertEqual(bridge.storage_file("shared:/Download/sample.apk"), apk)
                with self.assertRaises(ValueError):
                    bridge.storage_file("shared:/Download/../private.apk")
                with self.assertRaises(ValueError):
                    bridge.storage_file("shared:/Documents/sample.apk")

    def test_copy_verifies_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            home = pathlib.Path(temp)
            source = home / "source.apk"
            source.write_bytes(b"APK fixture bytes")
            with patch.object(pathlib.Path, "home", return_value=home):
                destination, digest, status = bridge.copy_apk_to_workspace(source)
                self.assertEqual(status, "copied_and_verified")
                self.assertEqual(destination.read_bytes(), source.read_bytes())
                self.assertEqual(digest, bridge.hash_file(destination))
                destination.write_bytes(b"different old file")
                with self.assertRaises(ValueError):
                    bridge.copy_apk_to_workspace(source)
                self.assertEqual(destination.read_bytes(), b"different old file")


class NetworkDiagnosticsTests(unittest.TestCase):
    def test_parse_default_route(self):
        gateway_hex = format(int.from_bytes(socket.inet_aton("192.168.1.1"), "little"), "08X")
        route = "Iface Destination Gateway Flags RefCnt Use Metric Mask\nwlan0 00000000 " + gateway_hex + " 0003 0 0 0 00000000 0 0 0\n"
        result = bridge.parse_default_route(route)
        self.assertEqual(result["interface"], "wlan0")
        self.assertEqual(result["gateway"], "192.168.1.1")

    def test_parse_default_route_ignores_down_routes(self):
        route = "Iface Destination Gateway Flags RefCnt Use Metric Mask\nwlan0 00000000 0101A8C0 0002 0 0 0 00000000 0 0 0\n"
        self.assertIsNone(bridge.parse_default_route(route))

    def test_netdiag_dispatch_rejects_arguments(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(bridge, "cmd_netdiag", return_value="network report"):
                self.assertEqual(bridge.run_command("netdiag", pathlib.Path(temp)), "exit_code: 0\nnetwork report")
            with self.assertRaises(ValueError):
                bridge.run_command("netdiag extra", pathlib.Path(temp))


if __name__ == "__main__":
    unittest.main()
