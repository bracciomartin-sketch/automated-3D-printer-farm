# -*- coding: utf-8 -*-
from __future__ import absolute_import

import json
import math
import socket

import octoprint.plugin
from octoprint.events import Events
from flask import jsonify

try:
    import requests
except Exception:
    requests = None


class Error_filamentPlugin(
    octoprint.plugin.StartupPlugin,
    octoprint.plugin.TemplatePlugin,
    octoprint.plugin.AssetPlugin,
    octoprint.plugin.SettingsPlugin,
    octoprint.plugin.EventHandlerPlugin,
    octoprint.plugin.BlueprintPlugin,
):
    # -------------------------
    # Settings
    # -------------------------
    def get_settings_defaults(self):
        return {
            # Per instance start value (user requested 1000g default)
            "filament_remaining_grams": 1000,

            # Receiver
            "receiver_base_url": "http://<thedata>:8000",

            # Conversion defaults (used only to compute job grams)
            # Typical PLA density ~1.24 g/cm³ (you can change later in UI)
            "filament_density_g_cm3": 1.24,

            # Used if we only have length (mm) and need to calculate volume
            "filament_diameter_mm": 1.75,
        }

    # -------------------------
    # UI
    # -------------------------
    def get_template_configs(self):
        return [dict(type="settings", custom_bindings=True)]

    def get_assets(self):
        return {
            "js": ["js/error_filament.js"],
            "css": ["css/error_filament.css"],
            "less": ["less/error_filament.less"],
        }

    # -------------------------
    # Helpers: instance ip/port
    # -------------------------
    def _get_octoprint_port(self):
        try:
            port = self._settings.global_get_int(["server", "port"])
            if port:
                return int(port)
        except Exception:
            pass
        return 0

    def _get_local_ip_best_effort(self):
        # Best-effort LAN IP for this instance
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            try:
                return socket.gethostbyname(socket.gethostname())
            except Exception:
                return "127.0.0.1"

    # -------------------------
    # Filament remaining getters/setters
    # -------------------------
    def _get_filament_remaining(self):
        try:
            v = self._settings.get_int(["filament_remaining_grams"])
            return int(v) if v is not None else 0
        except Exception:
            return 0

    def _set_filament_remaining(self, grams_int):
        grams_int = max(0, int(grams_int))
        self._settings.set_int(["filament_remaining_grams"], grams_int)
        self._settings.save()

    # -------------------------
    # Compute filament required for current job (grams)
    # -------------------------
    def _compute_job_filament_grams(self):
        """
        Tries to compute filament required for the current job in grams.

        Priority:
        1) Use OctoPrint job filament volume (cm^3) if available.
        2) Else use filament length (mm) and diameter (mm) to compute volume, then grams.

        Returns: int grams (rounded)
        """
        density = float(self._settings.get_float(["filament_density_g_cm3"]) or 1.24)
        diameter_mm = float(self._settings.get_float(["filament_diameter_mm"]) or 1.75)

        try:
            job = self._printer.get_current_job() or {}
        except Exception:
            job = {}

        filament = (job.get("filament") or {})

        # filament dict can be like {"tool0": {"length": 1234.5, "volume": 12.3}, "tool1": ...}
        total_volume_cm3 = 0.0
        total_length_mm = 0.0

        for tool_key, tool_val in filament.items():
            if not isinstance(tool_val, dict):
                continue

            vol = tool_val.get("volume", None)
            length = tool_val.get("length", None)

            if isinstance(vol, (int, float)):
                total_volume_cm3 += float(vol)

            if isinstance(length, (int, float)):
                total_length_mm += float(length)

        if total_volume_cm3 > 0:
            grams = total_volume_cm3 * density
            return int(round(grams))

        # Fallback: compute volume from length + diameter
        if total_length_mm > 0 and diameter_mm > 0:
            radius_cm = (diameter_mm / 10.0) / 2.0  # mm -> cm, then /2
            length_cm = total_length_mm / 10.0      # mm -> cm
            volume_cm3 = math.pi * (radius_cm ** 2) * length_cm
            grams = volume_cm3 * density
            return int(round(grams))

        # If nothing available, we can’t compute
        return 0

    # -------------------------
    # Blueprint API: GET /api/plugin/error_filament/filament
    # -------------------------
    @octoprint.plugin.BlueprintPlugin.route("/filament", methods=["GET"])
    def api_filament(self):
        return jsonify(filament_remaining=self._get_filament_remaining())

    # -------------------------
    # POST to receiver
    # -------------------------
    def _post_job_status(self, job_status, filament_remaining_int):
        if requests is None:
            self._logger.error("Python 'requests' not available; cannot POST to receiver.")
            return

        base_url = (self._settings.get(["receiver_base_url"]) or "").rstrip("/")
        if not base_url:
            self._logger.error("receiver_base_url is empty; cannot POST to receiver.")
            return

        url = base_url + "/job"

        payload = {
            "filament_remaining": int(filament_remaining_int),
            "ip": self._get_local_ip_best_effort(),
            "port": int(self._get_octoprint_port()),
            "job_status": str(job_status),
        }

        try:
            r = requests.post(url, json=payload, timeout=5)
            if r.status_code >= 400:
                self._logger.warning(
                    "Receiver POST failed: %s %s - %s",
                    r.status_code, r.reason, (r.text or "")[:500]
                )
            else:
                self._logger.info("Posted job status: %s payload=%s", url, json.dumps(payload))
        except Exception as e:
            self._logger.exception("Error posting job status to %s: %s", url, e)

    # -------------------------
    # Events: start / done
    # -------------------------
    def on_event(self, event, payload):
        if event == Events.PRINT_STARTED:
            remaining = self._get_filament_remaining()
            self._post_job_status("start", remaining)
            return

        if event == Events.PRINT_DONE:
            # subtract required filament
            used_grams = self._compute_job_filament_grams()
            before = self._get_filament_remaining()
            after = max(0, before - used_grams)

            self._logger.info(
                "PRINT_DONE: used=%sg before=%sg after=%sg",
                used_grams, before, after
            )

            self._set_filament_remaining(after)

            # POST updated remaining
            self._post_job_status("finish", after)
            return

    # -------------------------
    # Startup log
    # -------------------------
    def on_after_startup(self):
        self._logger.info("Error_filament plugin loaded (filament endpoint + start/done POST).")

    # -------------------------
    # Software update hook (unchanged)
    # -------------------------
    def get_update_information(self):
        return {
            "error_filament": {
                "displayName": "Error_filament Plugin",
                "displayVersion": self._plugin_version,
                "type": "github_release",
                "user": "you",
                "repo": "OctoPrint-Error_filament",
                "current": self._plugin_version,
                "pip": "https://github.com/you/OctoPrint-Error_filament/archive/{target_version}.zip",
            }
        }


__plugin_name__ = "Error_filament Plugin"
__plugin_pythoncompat__ = ">=3,<4"


def __plugin_load__():
    global __plugin_implementation__
    __plugin_implementation__ = Error_filamentPlugin()

    global __plugin_hooks__
    __plugin_hooks__ = {
        "octoprint.plugin.softwareupdate.check_config": __plugin_implementation__.get_update_information
    }
