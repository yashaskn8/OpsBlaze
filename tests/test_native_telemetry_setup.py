from scripts import verify_native_telemetry as lab


def test_ports_remain_reserved_until_complete_allocation(monkeypatch):
    active = set()

    class FakeSocket:
        number = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            if self.number is not None:
                active.remove(self.number)

        def bind(self, address):
            assert address == (lab.HOST, 0)
            # An available port can immediately be reused after a close.
            self.number = next(number for number in range(45000, 45010) if number not in active)
            active.add(self.number)

        def getsockname(self):
            return lab.HOST, self.number

    monkeypatch.setattr(lab.socket, "socket", FakeSocket)
    selected = lab.allocate_ports(6)
    assert len(set(selected)) == 6
    assert active == set()
