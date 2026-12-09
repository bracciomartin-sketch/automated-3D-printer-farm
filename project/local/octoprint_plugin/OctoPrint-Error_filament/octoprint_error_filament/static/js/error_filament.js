$(function () {
  function ErrorFilamentViewModel(parameters) {
    var self = this;

    // settingsViewModel injected
    self.settingsViewModel = parameters[0];

    // Observables
    self.instanceIp = ko.observable("");
    self.instancePort = ko.observable("");
    self.instancePortForEvents = ko.observable(0);

    self.filamentRemainingGrams = ko.observable(1000);
    self.filamentMultiplierPercent = ko.observable(0);
    self.receiverBaseUrl = ko.observable("http://<thedata>:8000");
    self.receiverApiKey = ko.observable("");
    self.aiErrorOptions = ko.observableArray([
      { label: "Bed adhesion", code: 1 },
      { label: "Layer shifting", code: 2 },
      { label: "Spaghetti", code: 3 }
    ]);
    self.selectedAiErrorCode = ko.observable(3);

    self.filamentRemainingFromApi = ko.observable("");
    self.simulateEventStatus = ko.observable("");

    // Called when settings dialog opens
    self.onSettingsShown = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;

      self.filamentRemainingGrams(s.filament_remaining_grams());
      self.filamentMultiplierPercent(s.filament_multiplier_percent && s.filament_multiplier_percent() || 0);
      self.receiverBaseUrl(s.receiver_base_url());
      self.receiverApiKey(s.receiver_api_key());

      self.instancePortForEvents((s.instance_port && s.instance_port()) || 0);

      self.refreshInstanceFromApi();
      self.refreshFilamentFromApi();
    };

    self.refreshInstanceFromApi = function () {
      OctoPrint.get("plugin/error_filament/instance")
        .done(function (data) {
          self.instanceIp((data && data.ip) ? String(data.ip) : "?");
          self.instancePort((data && typeof data.port !== "undefined") ? String(data.port) : "?");
        })
        .fail(function () {
          self.instanceIp("Error");
          self.instancePort("?");
        });
    };

    self.saveFilamentRemaining = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;
      s.filament_remaining_grams(parseInt(self.filamentRemainingGrams(), 10) || 0);
      self.settingsViewModel.saveData();
    };

    self.saveFilamentMultiplier = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;
      // In JS we save it, but we need to ensure the backend receives it
      s.filament_multiplier_percent(parseFloat(self.filamentMultiplierPercent()) || 0);
      self.settingsViewModel.saveData();
    };

    self.saveReceiverBaseUrl = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;
      s.receiver_base_url((self.receiverBaseUrl() || "").trim());
      self.settingsViewModel.saveData();
    };

    self.saveReceiverApiKey = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;
      s.receiver_api_key((self.receiverApiKey() || "").trim());
      self.settingsViewModel.saveData();
    };

    self.useCurrentPort = function () {
      var port = window.location.port || "";
      var portNum = port === "" ? 80 : parseInt(port, 10);
      self.instancePortForEvents(isNaN(portNum) ? 0 : portNum);
      self.saveInstancePort();
    };

    self.saveInstancePort = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;
      var val = parseInt(self.instancePortForEvents(), 10);
      s.instance_port(isNaN(val) || val < 0 ? 0 : val);
      self.settingsViewModel.saveData();
    };

    self.refreshFilamentFromApi = function () {
      OctoPrint.get("plugin/error_filament/filament")
        .done(function (data) {
          self.filamentRemainingFromApi(
            (data && typeof data.filament_remaining !== "undefined")
              ? String(data.filament_remaining)
              : "?"
          );
        })
        .fail(function () {
          self.filamentRemainingFromApi("Error");
        });
    };

    self.triggerStartTest = function () {
      OctoPrint.postJson("plugin/error_filament/simulate_event", { event: "start" })
        .done(function (data) {
          self.simulateEventStatus(
            "Start sent. Remaining: " +
              ((data && typeof data.filament_remaining !== "undefined")
                ? String(data.filament_remaining)
                : "?")
          );
          self.refreshFilamentFromApi();
        })
        .fail(function (xhr) {
          var err = (xhr && xhr.responseJSON && xhr.responseJSON.forward_error)
            ? xhr.responseJSON.forward_error
            : "Start test failed.";
          self.simulateEventStatus(err);
        });
    };

    self.triggerDoneTest = function () {
      OctoPrint.postJson("plugin/error_filament/simulate_event", { event: "done" })
        .done(function (data) {
          self.simulateEventStatus(
            "Done sent. Used: " +
              ((data && typeof data.used_grams !== "undefined") ? String(data.used_grams) : "?") +
              "g, Remaining: " +
              ((data && typeof data.after !== "undefined") ? String(data.after) : "?") +
              "g"
          );
          self.refreshFilamentFromApi();
        })
        .fail(function (xhr) {
          var err = (xhr && xhr.responseJSON && xhr.responseJSON.forward_error)
            ? xhr.responseJSON.forward_error
            : "Done test failed.";
          self.simulateEventStatus(err);
        });
    };

    self.triggerErrorTest = function () {
      OctoPrint.postJson("plugin/error_filament/simulate_event", { event: "error" })
        .done(function (data) {
          self.simulateEventStatus(
            "Error sent. Remaining: " +
              ((data && typeof data.filament_remaining !== "undefined")
                ? String(data.filament_remaining)
                : "?")
          );
          self.refreshFilamentFromApi();
        })
        .fail(function (xhr) {
          var err = (xhr && xhr.responseJSON && xhr.responseJSON.forward_error)
            ? xhr.responseJSON.forward_error
            : "Error test failed.";
          self.simulateEventStatus(err);
        });
    };

    self.triggerFailedTest = function () {
      OctoPrint.postJson("plugin/error_filament/simulate_event", { event: "failed" })
        .done(function (data) {
          self.simulateEventStatus(
            "Failed sent. Used: " +
              ((data && typeof data.used_grams !== "undefined") ? String(data.used_grams) : "?") +
              "g, Remaining: " +
              ((data && typeof data.after !== "undefined") ? String(data.after) : "?") +
              "g"
          );
          self.refreshFilamentFromApi();
        })
        .fail(function (xhr) {
          var err = (xhr && xhr.responseJSON && xhr.responseJSON.forward_error)
            ? xhr.responseJSON.forward_error
            : "Failed test failed.";
          self.simulateEventStatus(err);
        });
    };

    self.triggerAiErrorTest = function () {
      var selectedCode = parseInt(self.selectedAiErrorCode(), 10);
      if (isNaN(selectedCode)) {
        selectedCode = 3;
      }
      var selectedLabel = "Spaghetti";
      var options = self.aiErrorOptions();
      for (var i = 0; i < options.length; i++) {
        if (parseInt(options[i].code, 10) === selectedCode) {
          selectedLabel = options[i].label;
          break;
        }
      }

      OctoPrint.postJson("plugin/error_filament/simulate_ai_error", {
        error: selectedLabel,
        error_code: selectedCode
      })
        .done(function (data) {
          self.simulateEventStatus(
            "AI error sent: " +
              ((data && typeof data.error !== "undefined") ? String(data.error) : selectedLabel) +
              " (code " +
              ((data && typeof data.error_code !== "undefined") ? String(data.error_code) : String(selectedCode)) +
              ")"
          );
        })
        .fail(function (xhr) {
          var err = (xhr && xhr.responseJSON && xhr.responseJSON.forward_error)
            ? xhr.responseJSON.forward_error
            : "AI error test failed.";
          self.simulateEventStatus(err);
        });
    };
  }

  OCTOPRINT_VIEWMODELS.push({
    construct: ErrorFilamentViewModel,
    dependencies: ["settingsViewModel"],
    elements: ["#settings_plugin_error_filament"]
  });
});
