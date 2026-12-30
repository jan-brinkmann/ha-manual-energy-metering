/** Shared labels for entering and reviewing vehicle refuelings. */
const fuelLabels = {
  en: {
    description: "Leave the trip distance blank to use the difference between odometer readings.",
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
    confirmDelete: "Delete the refueling at {value} on {date}?",
    trip: "Trip distance (km)",
    automatic: "Automatic",
    value: "Odometer (km)",
    distance: "Distance (km)",
    liters: "Fuel volume (L)",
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
    invalid_refueling: "Enter a fuel type, a positive volume and a total in euros and cents. The trip distance must be at least 0 km.",
    non_monotonic: "The odometer must increase or stay the same between refuelings.",
  },
  de: {
    description: "Lass den Tageskilometerzähler leer, um die Strecke aus den Kilometerständen zu berechnen.",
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
    confirmDelete: "Tankvorgang bei {value} am {date} löschen?",
    trip: "Tageskilometerzähler (km)",
    automatic: "Automatisch",
    value: "Kilometerstand (km)",
    distance: "Strecke (km)",
    liters: "Getankte Menge (L)",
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
    invalid_refueling: "Gib eine Kraftstoffart, eine positive Literzahl und den Betrag in Euro und Cent ein. Die Strecke muss mindestens 0 km betragen.",
    non_monotonic: "Der Kilometerstand darf zwischen Tankvorgängen nicht sinken.",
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
  const { invalid_refueling, non_monotonic } = labels;
  return { ...base, ...labels, errors: { ...base.errors, invalid_refueling, non_monotonic } };
}

/**
 * Render the receipt inputs with localized text and optional fuel suggestions.
 * @param {object} host Card or panel supplying translations and HTML escaping.
 * @param {string[]} types Suggested fuel types.
 * @param {object} [draft] Raw input strings, including an optional trip override.
 * @returns {string} Form fields shared by both entry points.
 */
export function renderFuelFields(host, types, draft = {}) {
  const t = host._t;
  return `
    <label>
      <span>${t.trip}</span>
      <input id="trip_distance" inputmode="decimal" autocomplete="off"
        placeholder="${t.automatic}" value="${host._escapeAttribute(draft.trip_distance ?? "")}" />
    </label>
    <label>
      <span>${t.fuel_type}</span>
      <input id="fuel_type" list="fuel-types" maxlength="255" required
        autocomplete="off" value="${host._escapeAttribute(draft.fuel_type ?? "")}" />
      <datalist id="fuel-types">
        ${types.map((type) => `<option value="${host._escapeAttribute(type)}"></option>`).join("")}
      </datalist>
    </label>
    ${["liters", "amount"].map((key) => `
      <label>
        <span>${t[key]}</span>
        <input id="${key}" inputmode="decimal" autocomplete="off" required
          value="${host._escapeAttribute(draft[key] ?? "")}" />
      </label>
    `).join("")}
  `;
}

/**
 * Read the receipt without converting a blank trip distance to zero.
 * @param {object} host Card or panel supplying locale-aware number parsing.
 * @returns {object|null} Numeric inputs for the WebSocket request, or null on invalid input.
 */
export function parseFuelFields(host) {
  const fields = { fuel_type: host.shadowRoot.querySelector("#fuel_type").value.trim() };
  for (const key of ["trip_distance", "liters", "amount"]) {
    const raw = host.shadowRoot.querySelector(`#${key}`).value;
    if (key === "trip_distance" && !raw.trim()) {
      continue;
    }
    const value = host._parseNumber(raw);
    if (host._hasGroupingSeparator(raw) || !Number.isFinite(value) || value < 0) {
      return null;
    }
    fields[key] = value;
  }
  return fields.fuel_type && fields.liters > 0 ? fields : null;
}
