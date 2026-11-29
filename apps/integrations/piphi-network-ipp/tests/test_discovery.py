from __future__ import annotations

from piphi_network_ipp.discovery import SERVICE_TYPES, _Collector


def test_both_ipp_service_types_are_frozen() -> None:
    assert SERVICE_TYPES == ("_ipp._tcp.local.", "_ipps._tcp.local.")


def test_discovery_maps_rp_uuid_and_ipps_without_framework_internals() -> None:
    class Info:
        server = "printer.local."
        port = 631
        properties = {b"rp": b"ipp/print", b"UUID": b"uuid-1", b"ty": b"Office printer"}
        def parsed_addresses(self): return ["192.168.1.20"]
    class ZC:
        def get_service_info(self, *_args): return Info()
    collector = _Collector(ZC())
    collector.add_service(ZC(), "_ipps._tcp.local.", "Office._ipps._tcp.local.")
    item = collector.items["uuid-1"]
    assert item["uri"] == "ipps://printer.local:631/ipp/print"
    assert item["alias"] == "Office printer"


def test_discovery_never_replaces_ipps_with_ipp_for_the_same_uuid() -> None:
    class Info:
        server = "printer.local."
        port = 631
        properties = {b"rp": b"ipp/print", b"UUID": b"uuid-1", b"ty": b"Office printer"}

        def parsed_addresses(self):
            return ["192.168.1.20"]

    class ZC:
        def get_service_info(self, *_args):
            return Info()

    collector = _Collector(ZC())
    collector.add_service(ZC(), "_ipps._tcp.local.", "Office._ipps._tcp.local.")
    collector.add_service(ZC(), "_ipp._tcp.local.", "Office._ipp._tcp.local.")

    assert list(collector.items) == ["uuid-1"]
    assert collector.items["uuid-1"]["uri"] == "ipps://printer.local:631/ipp/print"
