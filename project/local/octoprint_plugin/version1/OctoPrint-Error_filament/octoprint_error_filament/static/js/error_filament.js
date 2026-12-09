$(function () {
  function ErrorFilamentViewModel(parameters) {
    var self = this;

    // settingsViewModel injected
    self.settingsViewModel = parameters[0];

    // Observables
    self.instanceIp = ko.observable("");
    self.instancePort = ko.observable("");

    self.filamentRemainingGrams = ko.observable(1000);
    self.filamentDensity = ko.observable(1.24);
    self.filamentDiameter = ko.observable(1.75);
    self.receiverBaseUrl = ko.observable("http://<thedata>:8000");

    self.filamentRemainingFromApi = ko.observable("");

    // Called when settings dialog opens
    self.onSettingsShown = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;

      self.filamentRemainingGrams(s.filament_remaining_grams());
      self.filamentDensity(s.filament_density_g_cm3());
      self.filamentDiameter(s.filament_diameter_mm());
      self.receiverBaseUrl(s.receiver_base_url());

      // Instance address (from browser)
      self.instanceIp(window.location.hostname || "");
      self.instancePort(window.location.port || "");

      self.refreshFilamentFromApi();
    };

    self.saveFilamentRemaining = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;
      s.filament_remaining_grams(parseInt(self.filamentRemainingGrams(), 10) || 0);
      self.settingsViewModel.saveData();
    };

    self.saveDensity = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;
      s.filament_density_g_cm3(parseFloat(self.filamentDensity()) || 0);
      self.settingsViewModel.saveData();
    };

    self.saveDiameter = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;
      s.filament_diameter_mm(parseFloat(self.filamentDiameter()) || 0);
      self.settingsViewModel.saveData();
    };

    self.saveReceiverBaseUrl = function () {
      var s = self.settingsViewModel.settings.plugins.error_filament;
      s.receiver_base_url((self.receiverBaseUrl() || "").trim());
      self.settingsViewModel.saveData();
    };

    self.refreshFilamentFromApi = function () {
      OctoPrint.get("api/plugin/error_filament/filament")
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
  }

  OCTOPRINT_VIEWMODELS.push({
    construct: ErrorFilamentViewModel,
    dependencies: ["settingsViewModel"],
    elements: ["#settings_plugin_error_filament"]
  });
});
