import os
import sys
import unittest
from types import SimpleNamespace

SCRIPT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import teleradio_tamagotchi as tg


class TestParsers(unittest.TestCase):
    def test_parse_lpstat_o(self):
        out = (
            "Honeywell_PC42E-419  david   4096   Tue Dec  8 19:10:00 2026\n"
            "Laser_HP-12          root    8192   Tue Dec  8 19:10:05 2026\n"
        )
        jobs = tg.parse_lpstat_o(out)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0]["id"], "Honeywell_PC42E-419")
        self.assertEqual(jobs[0]["printer"], "Honeywell_PC42E")
        self.assertEqual(jobs[1]["printer"], "Laser_HP")

    def test_parse_lpstat_p_idle_and_disabled(self):
        ok_out = "printer Honeywell_PC42E is idle.  enabled since Tue Dec 8\n"
        printers, err = tg.parse_lpstat_p(ok_out)
        self.assertEqual(printers, ["Honeywell_PC42E"])
        self.assertEqual(err, "")

        err_out = "printer Honeywell_PC42E disabled since Tue Dec 8 -\n\tPaused\n"
        printers, err = tg.parse_lpstat_p(err_out)
        self.assertEqual(printers, ["Honeywell_PC42E"])
        self.assertIn("Honeywell_PC42E", err)

    def test_parse_proc_wireless(self):
        content = (
            "Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE\n"
            " face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22\n"
            " wlan0: 0000   56.  -54.  -256        0      0      0      0      0        0\n"
        )
        pct, dbm = tg.parse_proc_wireless(content, preferred_iface="wlan0")
        self.assertEqual(pct, 80)
        self.assertEqual(dbm, -54)


class TestStateMachine(unittest.TestCase):
    def test_all_six_states_priority(self):
        online_net = tg.NetworkStatus(online=True, local_ip="192.168.1.10", interface="wlan0")
        offline_net = tg.NetworkStatus(online=False, local_ip="192.168.1.10", interface="wlan0")

        self.assertEqual(
            tg.compute_tamagotchi_state(online_net, tg.PrintStatus(usb_devices=["/dev/usb/lp0"])),
            tg.STATE_IDLE,
        )
        self.assertEqual(
            tg.compute_tamagotchi_state(online_net, tg.PrintStatus()),
            tg.STATE_NO_PRINTER,
        )
        self.assertEqual(
            tg.compute_tamagotchi_state(online_net, tg.PrintStatus(cups_jobs=[{"id": "P-1"}])),
            tg.STATE_PRINTING,
        )
        self.assertEqual(tg.compute_tamagotchi_state(offline_net, tg.PrintStatus()), tg.STATE_OFFLINE)
        self.assertEqual(
            tg.compute_tamagotchi_state(offline_net, tg.PrintStatus(usb_busy=True)),
            tg.STATE_OFFLINE_PRINTING,
        )
        self.assertEqual(
            tg.compute_tamagotchi_state(
                offline_net,
                tg.PrintStatus(usb_busy=True, stuck=True, stuck_reason="Atasco"),
            ),
            tg.STATE_ERROR_STUCK,
        )


class TestPrintMonitor(unittest.TestCase):
    def test_cups_completion_and_stuck_timeout(self):
        now = [100.0]
        lpstat_o_output = [""]
        lpstat_p_output = ["printer HP is idle.  enabled since Mon\n"]

        def fake_cmd(cmd, _timeout):
            if cmd == ["lpstat", "-o"]:
                return 0, lpstat_o_output[0], ""
            if cmd == ["lpstat", "-p"]:
                return 0, lpstat_p_output[0], ""
            return 1, "", ""

        mon = tg.PrintMonitor(
            stuck_timeout=10,
            cmd_runner=fake_cmd,
            usb_finder=lambda: [],
            usb_busy_checker=lambda _devs: False,
            clock=lambda: now[0],
        )

        # Trabajo inicia en t=100
        lpstat_o_output[0] = "HP-10 david 1024 Tue\n"
        mon.probe_once()
        st = mon.snapshot()
        self.assertEqual(len(st.cups_jobs), 1)
        self.assertFalse(st.stuck)
        self.assertEqual(st.session_count, 0)

        # Trabajo sigue activo a los 12s -> alerta atascado
        now[0] = 112.0
        mon.probe_once()
        st = mon.snapshot()
        self.assertTrue(st.stuck)
        self.assertGreaterEqual(st.stuck_seconds, 12)

        # Trabajo finaliza -> incrementa contador y quita atasco
        lpstat_o_output[0] = ""
        now[0] = 113.0
        mon.probe_once()
        st = mon.snapshot()
        self.assertFalse(st.stuck)
        self.assertEqual(st.session_count, 1)

    def test_usb_mtime_triggers_burst_and_increments_counter(self):
        now = [50.0]
        mtime = [1000]

        mon = tg.PrintMonitor(
            usb_burst=3.0,
            cmd_runner=lambda _c, _t: (127, "", "not found"),
            usb_finder=lambda: ["/dev/usb/lp0"],
            usb_busy_checker=lambda _d: False,
            stat_fn=lambda _p: SimpleNamespace(st_mtime_ns=mtime[0]),
            clock=lambda: now[0],
        )

        # Baseline inicial: no cuenta aún
        mon.probe_once()
        self.assertEqual(mon.snapshot().session_count, 0)
        self.assertFalse(mon.snapshot().usb_active_burst)

        # Escritura directa en /dev/usb/lp0
        mtime[0] = 2000
        now[0] = 51.0
        mon.probe_once()
        st = mon.snapshot()
        self.assertEqual(st.session_count, 1)
        self.assertTrue(st.usb_active_burst)

        # Tras 3.5s termina la animación
        now[0] = 54.5
        mon.probe_once()
        self.assertFalse(mon.snapshot().usb_active_burst)


class TestRenderFrame(unittest.TestCase):
    def test_frame_respects_terminal_dimensions_without_os_clear(self):
        script_path = os.path.join(SCRIPT_DIR, "teleradio_tamagotchi.py")
        with open(script_path, "r", encoding="utf-8") as f:
            source = f.read()
        self.assertNotIn("os.system", source)

        for cols, rows in ((80, 24), (120, 35)):
            for step in range(6):
                net, prn = tg._demo_snapshot(step)
                frame = tg.render_frame(net, prn, cols, rows, tick=step, use_ascii=False, kiosk=True)
                self.assertTrue(frame.startswith("\x1b[H"))
                self.assertTrue(frame.endswith("\x1b[J"))
                body = frame[len("\x1b[H") : -len("\x1b[J")]
                rendered_lines = body.split("\r\n")
                self.assertLessEqual(len(rendered_lines), rows)
                for line in rendered_lines:
                    clean = tg.strip_ansi(line)
                    self.assertEqual(len(clean), cols)


if __name__ == "__main__":
    unittest.main()
