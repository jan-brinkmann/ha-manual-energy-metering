/** Shared labels for entering and reviewing vehicle refuelings. */
const fuelLabels = {
  en: {
    dateTime: "Date and time",
    readingDate: "Date and time",
    meterReading: "Odometer",
    lastReading: "Last odometer reading",
    lastReadingDate: "Last refueling",
    completeHistory: "View all refuelings",
    newReading: "Add refueling",
    editReading: "Edit refueling",
    editInitial: "Edit starting odometer reading",
    add: "Add refueling",
    readings: "Refuelings",
    pageDescription: "Page {page} of {pages} · {count} refuelings in total",
    empty: "No refuelings recorded yet.",
    added: "Refueling saved.",
    updated: "Refueling updated.",
    deleted: "Refueling deleted.",
    confirmDelete: "Delete the refueling on {date}?",
    meter_finalized: "This vehicle has been finalized.",
    trip: "Trip distance (km)",
    automatic: "Calculate from odometer readings",
    days_since_last_refueling: "Days since last refueling",
    automaticDays: "Calculate automatically",
    days: "Days",
    value: "Odometer (km)",
    distance: "Distance (km)",
    liters: "Fuel volume (L)",
    full_tank: "Full tank",
    full: "Full",
    amount: "Receipt total (€)",
    fuel_type: "Fuel type",
    consumption: "Consumption (L/100 km)",
    price_per_liter: "Price (€/L)",
    cost_per_100km: "Cost (€/100 km)",
    total_liters: "Total fuel (L)",
    total_amount: "Total cost (€)",
    total_distance: "Total distance (km)",
    average_consumption: "Average consumption (L/100 km)",
    average_price_per_liter: "Average price (€/L)",
    average_cost_per_100km: "Average cost (€/100 km)",
    average_days_since_last_refueling: "Average days between refuelings",
    all_averages: "All averages",
    invalid_refueling: "Enter a positive fuel volume and a trip distance. With a previous odometer reading, you can enter the current reading instead. Enter any cost in euros and cents.",
    non_monotonic: "The odometer must increase or stay the same between refuelings.",
    fuel_history_too_long: "The first and last entries must be no more than 100 years apart. Check both dates.",
  },
  de: {
    dateTime: "Datum und Uhrzeit",
    readingDate: "Datum und Uhrzeit",
    meterReading: "Kilometerstand",
    lastReading: "Letzter Kilometerstand",
    lastReadingDate: "Letzter Tankvorgang",
    completeHistory: "Alle Tankvorgänge anzeigen",
    newReading: "Tankvorgang hinzufügen",
    editReading: "Tankvorgang bearbeiten",
    editInitial: "Anfangskilometerstand bearbeiten",
    add: "Tankvorgang hinzufügen",
    readings: "Tankvorgänge",
    pageDescription: "Seite {page} von {pages} · {count} Tankvorgänge insgesamt",
    empty: "Noch keine Tankvorgänge erfasst.",
    added: "Tankvorgang gespeichert.",
    updated: "Tankvorgang aktualisiert.",
    deleted: "Tankvorgang gelöscht.",
    confirmDelete: "Tankvorgang am {date} löschen?",
    meter_finalized: "Dieses Fahrzeug ist finalisiert.",
    trip: "Tageskilometer (km)",
    automatic: "Automatisch aus Kilometerständen berechnen",
    days_since_last_refueling: "Tage seit dem letzten Tankvorgang",
    automaticDays: "Automatisch berechnen",
    days: "Tage",
    value: "Kilometerstand (km)",
    distance: "Strecke (km)",
    liters: "Getankte Menge (L)",
    full_tank: "Vollgetankt",
    full: "Voll",
    amount: "Rechnungsbetrag (€)",
    fuel_type: "Kraftstoffart",
    consumption: "Verbrauch (L/100 km)",
    price_per_liter: "Preis (€/L)",
    cost_per_100km: "Kosten (€/100 km)",
    total_liters: "Gesamtmenge (L)",
    total_amount: "Gesamtkosten (€)",
    total_distance: "Gesamtstrecke (km)",
    average_consumption: "Durchschnittsverbrauch (L/100 km)",
    average_price_per_liter: "Durchschnittspreis (€/L)",
    average_cost_per_100km: "Durchschnittskosten (€/100 km)",
    average_days_since_last_refueling: "Durchschnittliche Tage zwischen Tankvorgängen",
    all_averages: "Alle Durchschnittswerte",
    invalid_refueling: "Gib eine positive Literzahl und die Tageskilometer ein. Liegt ein vorheriger Kilometerstand vor, reicht der aktuelle Kilometerstand. Gib Kosten in Euro und Cent an.",
    non_monotonic: "Der Kilometerstand darf zwischen Tankvorgängen nicht sinken.",
    fuel_history_too_long: "Zwischen dem ersten und dem letzten Eintrag dürfen höchstens 100 Jahre liegen. Prüfe beide Datumsangaben.",
  },
};

/**
 * Overlay vehicle labels and error messages on the card or panel translations.
 * @param {object} base Base translations for the active view.
 * @param {"de"|"en"} language Active language.
 * @returns {object} Vehicle translations.
 */
export function fuelTranslations(base, language) {
  const labels = fuelLabels[language];
  const { invalid_refueling, non_monotonic, fuel_history_too_long, meter_finalized } =
    labels;
  return {
    ...base,
    ...labels,
    errors: {
      ...base.errors,
      invalid_refueling,
      non_monotonic,
      fuel_history_too_long,
      meter_finalized,
    },
  };
}

/**
 * Render the receipt inputs with localized text and optional fuel suggestions.
 * @param {object} host Card or panel supplying translations and HTML escaping.
 * @param {string[]} types Suggested fuel types.
 * @param {object} [draft] Raw input strings and the saved full-tank flag.
 * @returns {string} Form fields shared by both entry points.
 */
export function renderFuelFields(host, types, draft = {}) {
  const t = host._t;
  return `
    <label class="fuel-detail">
      <span>${t.trip}</span>
      <input id="trip_distance" inputmode="decimal" autocomplete="off"
        placeholder="${t.automatic}" title="${t.automatic}"
        value="${host._escapeAttribute(draft.trip_distance ?? "")}" />
    </label>
    <label class="fuel-detail">
      <span>${t.days_since_last_refueling}</span>
      <input id="days_since_last_refueling" inputmode="decimal" autocomplete="off"
        placeholder="${t.automaticDays}" title="${t.automaticDays}"
        value="${host._escapeAttribute(draft.days_since_last_refueling ?? "")}" />
    </label>
    <label class="fuel-detail">
      <span>${t.fuel_type}</span>
      <input id="fuel_type" list="fuel-types" maxlength="255"
        autocomplete="off" value="${host._escapeAttribute(draft.fuel_type ?? "")}" />
      <datalist id="fuel-types">
        ${types.map((type) => `<option value="${host._escapeAttribute(type)}"></option>`).join("")}
      </datalist>
    </label>
    <div class="fuel-volume">
      <label>
        <span>${t.liters}</span>
        <input id="liters" inputmode="decimal" autocomplete="off" required
          value="${host._escapeAttribute(draft.liters ?? "")}" />
      </label>
      <label class="full-tank-option">
        <input id="full_tank" type="checkbox" ${draft.full_tank === false ? "" : "checked"} />
        <span>${t.full_tank}</span>
      </label>
    </div>
    <label>
      <span>${t.amount}</span>
      <input id="amount" inputmode="decimal" autocomplete="off"
        value="${host._escapeAttribute(draft.amount ?? "")}" />
    </label>
  `;
}

/**
 * Read the receipt, omitting blank optional fields and preserving zero values.
 * @param {object} host Card or panel supplying locale-aware number parsing.
 * @returns {object|null} Numeric inputs for the WebSocket request, or null on invalid input.
 */
export function parseFuelFields(host) {
  const fields = { full_tank: host.shadowRoot.querySelector("#full_tank").checked };
  const fuelType = host.shadowRoot.querySelector("#fuel_type").value.trim();
  if (fuelType) {
    fields.fuel_type = fuelType;
  }
  for (const key of ["trip_distance", "days_since_last_refueling", "liters", "amount"]) {
    const raw = host.shadowRoot.querySelector(`#${key}`).value;
    if (key !== "liters" && !raw.trim()) {
      continue;
    }
    const value = host._parseNumber(raw);
    if (host._hasGroupingSeparator(raw) || !Number.isFinite(value) || value < 0) {
      return null;
    }
    fields[key] = value;
  }
  return fields.liters > 0 ? fields : null;
}
