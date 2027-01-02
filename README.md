[Deutsche Dokumentation](README.de.md)

*Please leave a* :star: *if you find this integration useful!* :blush:

# Manual Energy Metering

<p align="center">
  <img
    src="custom_components/manual_energy_metering/frontend/icons/banner.png"
    alt="Manual Energy Metering banner"
    width="100%"
    style="display: block; width: 100%; background-color: #ffffff;"
  >
</p>

[![Listed in the Home Assistant Marketplace catalog](https://img.shields.io/badge/Marketplace-In%20catalog-2e7d32?logo=homeassistant&logoColor=white)](https://github.com/hacs/default/pull/10483#event-33597710680)
[![Reported Home Assistant installations](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json&query=%24.manual_energy_metering.total&label=usage&suffix=%20installs&logo=homeassistant&logoColor=white&cacheSeconds=15600)](https://analytics.home-assistant.io/integrations/)
[![Release](https://img.shields.io/github/v/release/jan-brinkmann/ha-manual-energy-metering?label=release)](https://github.com/jan-brinkmann/ha-manual-energy-metering/releases/latest)
![GitHub commits since latest release](https://img.shields.io/github/commits-since/jan-brinkmann/ha-manual-energy-metering/latest)
[![Commit activity](https://img.shields.io/github/commit-activity/m/jan-brinkmann/ha-manual-energy-metering)](https://github.com/jan-brinkmann/ha-manual-energy-metering/commits/main)
[![Validate](https://github.com/jan-brinkmann/ha-manual-energy-metering/actions/workflows/validate.yml/badge.svg)](https://github.com/jan-brinkmann/ha-manual-energy-metering/actions/workflows/validate.yml)

`Manual Energy Metering` is a custom integration for Home Assistant. It is
intended for Home Assistant users who, for various reasons, cannot equip their
meters with a reading device that automatically makes meter readings available
to Home Assistant.

In a German-language Home Assistant interface, the integration is displayed as
**Manuelle Energiemessung**.

## Core features

- Create multiple independent manual meters, each with its own sensor entity and
  long-term statistic.
- Add, edit, and delete dated readings, including readings between existing
  historical values.
- Linearly interpolate consumption into hourly values for the Home Assistant
  Energy Dashboard.
- Enter readings in the physical meter's unit and display consumption in
  another unit in the Energy Dashboard, such as reading in `m³` and
  displaying consumption in `kWh`.
- Close gaps or enter records maintained by hand or in spreadsheets over years
  or decades.
- Enter readings from a compact dashboard card, optionally with external
  Vision-LLM photo recognition.
- Export and import meters as CSV files, including compatible histories from
  other Home Assistant integrations.

## Supported meters

| Meter type | Units | Example uses
| --- | --- | --- |
| Electricity | `cal`, `Gcal`, `GJ`, `GWh`, `J`, `kcal`, `kJ`, `kWh`, `Mcal`, `MJ`, `mWh`, `MWh`, `thm`, `TWh`, `Wh` | Main electricity meter for consumption and/or feed-in, PV generation |
| Gas | `CCF`, `ft³`, `L`, `MCF`, `m³`, plus all the electricity units above | Gas heating, district heating station |
| Water | `CCF`, `ft³`, `gal`, `L`, `MCF`, `m³` | Main water meter, garden water meter |
| Vehicle | `km`, `d`, `L`, `€`, `L/100 km`, `€/L` | Refueling a car with a combustion engine |

`gal` denotes US gallons and `thm` denotes US therms.

The readings are retained in the `.storage` directory used by Home Assistant.

<!-- ha-marketplace:exclude-start -->

## Installation

### Marketplace

The Marketplace is directly built into Home Assistant. You can
install **Manual Energy Metering** from the default catalog without a GitHub
account.

[![Open Manual Energy Metering in the Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=jan-brinkmann&repository=ha-manual-energy-metering&category=integration)

1. As an administrator, open **Settings > Marketplace** and read and accept the
   community-content notice when prompted.
2. Search for **Manual Energy Metering**, open the result, and select
   **Install**. Confirm the version in the installation dialog.
3. If Home Assistant requests a restart under **Settings > System > Repairs**,
   restart before setting up your meters.

[Marketplace documentation](https://www.home-assistant.io/integrations/marketplace/)

### Alternative: Manual installation from GitHub

1. Open the **Releases** page of this repository on GitHub.
2. Download **Source code (zip)** from the latest release and extract it.
3. Copy the complete `custom_components/manual_energy_metering` directory from
   the extracted repository to
   `<configuration_directory>/custom_components/manual_energy_metering`.
   On Home Assistant OS, this path usually starts with `/config`. Create the
   `custom_components` directory if it does not exist yet.
4. Verify that the file is located at
   `<configuration_directory>/custom_components/manual_energy_metering/manifest.json`.
   An additional directory level named after the ZIP archive is incorrect here.
5. Fully restart Home Assistant.

<!-- ha-marketplace:exclude-end -->

## Setting up meters

After installation, complete the integration setup if it opens automatically.
To open it yourself, go to **Settings > Devices & services > Add integration**
and select **Manual Energy Metering**. Create a separate integration entry for
each physical meter.

**Manual Energy Metering** then appears as its own card on the
**Integrations** tab. Clicking the card shows a separate configuration entry for
each meter that has been created.

## Updating

### Updating through the Marketplace (Home Assistant 2026.11 or later)

1. Open **Settings > Marketplace** and accept the community-content notice if
   prompted.
2. Open **Settings > Updates**, select **Manual Energy Metering**, and install
   the offered release.
3. Fully restart Home Assistant to apply the update. The restart reminder
   appears under **Settings > System > Repairs**.

### Manual update

1. Download and extract the archive for the desired, preferably latest, GitHub
   release.
2. Completely replace the existing
   `<configuration_directory>/custom_components/manual_energy_metering`
   directory with the directory of the same name from the new release. Do not
   copy the entire repository into `custom_components`.
3. Fully restart Home Assistant. Reloading the integration is not sufficient
   after updating its code.

Existing integration entries do not need to be deleted or recreated for an
update. Meter readings and configuration are stored by Home Assistant outside
the integration directory and remain intact when that directory is replaced.
Regardless, regularly back up your installation before Home Assistant updates.

## Managing meter readings

Open **Settings > Devices & services**, select **Manual Energy Metering** on
the **Integrations** tab, and click the gear icon for the desired meter.

The management page lets you add, edit, delete, and browse the complete reading
history. Readings can also be added between two existing readings. The
interpolations are then adjusted accordingly.

When creating a meter, select the unit the physical meter uses. This is the
primary entity's unit and the unit for entering readings. Under **Secondary
entities**, select or deselect other units of the meter type. Each selected
unit has its own sensor and a column of converted readings.

To finalize a meter, open **Reconfigure** for that meter, turn on **Finalize
meter**, and save. The management page and dashboard card hide the reading
forms. Finalization blocks adding, editing, and deleting readings, including
through automations. You can still view the history, export CSV files, and
deselect secondary entities. Turn off **Finalize meter** and save to change
readings or add secondary entities again.

Use **Export CSV** on this page to download all recorded meter readings. When
adding another meter, choose **Import an exported CSV file**. You can replace
the suggested meter name during import.

You can also transfer the hourly history of a compatible physical meter from
one Home Assistant instance to another:

1. On the source instance, open **Settings > Devices & services > Add
   integration > Manual Energy Metering**.
2. Choose **Export an Energy Dashboard meter**, select its meter and type,
   choose an available CSV unit, and download the file.
3. On the target instance, add **Manual Energy Metering** again and choose
   **Import an exported CSV file**.

CSV import and export support every unit listed for the meter type. The
primary unit is set when the meter is created. Importing the CSV in another
unit creates a separate, independent meter with that primary unit. Physical gas
histories default to `kWh` for energy and `m³` for volume on export. Water
histories default to `L`. Existing gaps in the hourly history remain gaps after
import.
Negative hourly consumption caused by inaccurate source data is exported as
`0`. Its original value is retained in the CSV column `original_change` and
listed on the export page.

The actions `manual_energy_metering.add_reading` and
`manual_energy_metering.delete_reading` are also available under
**Developer tools > Actions** and can be used in automations. Deleting a
reading requires its exact stored timestamp.

### Track refuelings

Select **Vehicle (refueling)** when creating an entry and give the car a name.
The next step lets you upload your refueling history as a CSV file. Leave the
file field empty to start with an empty vehicle.

Use the vehicle's gear icon to add, edit or delete refuelings. To enter a
refueling on your dashboard, select the vehicle's odometer in the
**Manual Energy Metering** card.

Open **Reconfigure** for the vehicle, turn on **Finalize vehicle** and save.
The vehicle overview and dashboard card hide the entry form. Finalization
blocks adding, editing, deleting and importing refuelings, including changes
through automations. You can still view the history and export refuelings as
CSV. As long as the vehicle is enabled in Home Assistant, its data remains
part of vehicle comparisons and fleet statistics. Turn off **Finalize vehicle**
and save to allow changes again.

Enter the date, time, trip distance and liters added. If the previous entry
has an odometer reading, you can enter the current reading to calculate the
trip distance. Manually entered distances take precedence. Inserting, editing
or deleting a refueling recalculates automatic distances. Consumption and cost
per 100 km require a positive total distance for the refueling interval.

Enter a decimal such as **1.5** in **Days since last refueling**, or leave
the field blank to calculate the elapsed time between the two refuelings.
36 hours equals 1.5 days. The first refueling has no interval unless you
enter one. A starting odometer reading only establishes the baseline for distance.

When editing, a blank field means the interval is automatic. Inserting,
moving or deleting a refueling recalculates affected automatic intervals
and preserves manual entries. Clear the field and save to switch back to
automatic calculation.

**Full tank** is checked by default. Clear it for a partial refueling.
Consumption and cost per 100 km stay blank until the next full tank. The
integration then adds the liters, costs and trip distances for the consecutive
partial refuelings and the final full tank. It assigns both rates to all of
those entries. For example, 10 L for €15 over 100 km followed by 20 L for €30
over 400 km gives **6 L/100 km** and **€9/100 km** for both entries.
The **Full** column shows the checkbox. Edit the entry to
change its status.

The odometer, fuel type and receipt total in euros and cents are optional.
If the amount is missing, the price per liter, total cost and both cost
averages are blank for that refueling. Cost per 100 km stays blank for the
entire interval until all amounts are available.

For a trip of 500 km with 40 L costing €68.40, the table shows **8 L/100 km**
(`40 ÷ 500 × 100`), **€1.71/L** (`68.40 ÷ 40`) and **€13.68/100 km**
(`68.40 ÷ 500 × 100`).

Each vehicle has 16 sensors for the odometer, trip distance, days since
the previous refueling, fuel volume,
receipt total, fuel type, consumption, price per liter, cost per 100 km,
**total fuel volume**,
**total fuel cost**, **total distance driven**, **average fuel consumption**,
**average price per liter**, **average cost per 100 km** and **average days
between refuelings**.

After updating and restarting Home Assistant, the integration automatically
adds the new sensors to existing vehicles, fills in missing intervals once
even for finalized vehicles, and builds the full history.

At each refueling, the integration divides the sum of known intervals in
days by their count, including partial refuelings. For example, intervals
of 1.5 and 3 days give an average of 2.25 days.

Total distance adds up the entered and calculated trip distances from the
first refueling onward. All receipts contribute to total fuel volume.
Total cost includes the known amounts.
Average consumption uses completed refueling intervals with a known, positive
total distance. The integration divides their combined liters by their combined
distance and multiplies by 100. The previous average stays in effect until
the next full tank.

The average price per liter is the total cost divided by the fuel volume
for receipts with a known amount. Average cost per 100 km uses only completed
intervals with all amounts available and a positive total distance. The integration
divides their combined cost by their combined distance and multiplies by 100.

The integration calculates running totals and averages at each refueling
and linearly interpolates numeric values between refuelings. History shows
the odometer and running totals at the end of each hour and time-weighted
hourly averages for the other numeric measurements. Fuel type changes at the
time of refueling and follows Home Assistant Recorder's state retention period.
The management table shows every refueling with its exact timestamp and
calculated values.

With at least two enabled vehicles, the vehicle overview shows available
history links under **Compare vehicles** and **All vehicles combined**.
Under **Compare vehicles**, you can compare all 16 sensors. Each measurement
has a link once at least two enabled vehicles have data and an enabled sensor
for it. Select **All averages** to open the available averages for consumption,
price per liter, cost per 100 km and days between refuelings together in
Home Assistant History.

The first enabled vehicle creates eight shared sensors. Search for **All vehicles**
under **Settings → Devices & services → Entities** to find total fuel volume (L),
total fuel cost (€), total distance (km), average fuel consumption (L/100 km),
average price per liter (€/L), average cost per 100 km (€/100 km), days since
the previous refueling and average days between refuelings.
**All vehicles combined** in the vehicle overview links to their histories.

The fleet shows the days since the previous refueling of the same vehicle
at each stop. The fleet average counts each known interval across enabled
vehicles once, including simultaneous refuelings.

The sensors update automatically when you change receipts or enable or disable
vehicles. Partial refuelings immediately contribute to the totals. A full tank
on **the same vehicle** closes the interval and adds its fuel and distance to
the average consumption calculation. Average cost per 100 km uses completed
intervals with all costs recorded. Average price per liter includes every
purchase with a known amount.

For automations, use `manual_energy_metering.add_refueling` with
`config_entry_id`, `timestamp`, `liters` and `trip_distance`. If the previous entry
has an odometer reading, you can supply `odometer` in place of `trip_distance`.
`days_since_last_refueling`, `amount` and `fuel_type` are optional.
Set `full_tank` to `false` for a partial
refueling. It defaults to `true`. Adding a refueling at the same timestamp
replaces the previous entry. Use `manual_energy_metering.delete_reading`
with the stored timestamp to remove it.

### Export and import refuelings as CSV

Select **Export CSV** on the vehicle overview to download all refuelings.
The file includes all 22 columns of the vehicle format. Unused columns such
as `Reifen`, `Tankstelle` and `Verbrauch` stay empty. The integration
recalculates consumption on import.

The export writes the local date in `Datum` and the time in `Bemerkung`.
It quotes both `Währung` and `Bemerkung`. The import recognizes `18:47 Uhr`
and `18:47` within free text such as `Refueled at 18:47 Uhr on the way home`.
If a remark contains different times, the import reports the affected line.
It sets seconds to zero for new entries and assigns
distinct seconds to entries in the same minute. It preserves stored times.

When the interval matches the elapsed time between consecutive refuelings,
`Bemerkung` contains only the time. For a different interval, the export
writes a remark such as `18:47 Uhr; 2,50 Tage seit dem letzten Tankvorgang`.
It also includes any interval entered for the first refueling.

The import reads the day count from free text, including
`Tage seit dem letzten Tankvorgang: 2.5`. When the remark omits the count,
the integration calculates the interval from the timestamps. Reimporting
an explicit count can replace an automatic interval. Existing manual values
take precedence. The import reports the line if a remark contains conflicting
day counts.

Choose **Import refuelings** when creating a vehicle. For an existing vehicle,
open the integration under **Settings → Devices & services** and select
**Reconfigure** for the vehicle. Select a semicolon-separated UTF-8 file.
Use a decimal comma or point and enter the costs in EUR. The file may contain
additional columns. The first and last entries in the vehicle's history,
including stored entries, must be no more than 100 years apart.

```csv
Datum;Km-Stand;Teil-Km;Spritmenge;Kosten;Währung;Tankart;Kraftstoff;Bemerkung
23.02.2010;1500;500;40,00;68,40;"EUR";1;7;"18:47 Uhr"
03.02.2010;1000;;;;"";3;7;"08:15 Uhr"
```

The CSV requires the date (`Datum`, `DD.MM.YYYY`), fuel volume (`Spritmenge`)
and at least one of the odometer (`Km-Stand`) and trip distance (`Teil-Km`)
columns. Cost (`Kosten`), currency (`Währung`), refueling type (`Tankart`)
and fuel code (`Kraftstoff`) are optional.
You can also use `Tachostand`, `Distanz` and `Gesamtkosten` for the odometer,
distance and cost. The integration calculates missing distances from the
odometer and derives consumption and price per liter from the receipts.

The `Tankart` column marks full refuelings with `1` and partial ones with `2`.
When the value is missing, the integration assumes a full tank. An initial
refueling (`3`) without a volume or cost supplies the starting odometer reading.
The import skips invalidated entries (`0`). For example, fuel codes `7` and
`20` represent Super and E10. For custom fuel grades, `Kraftstoff` contains
the entered name.

The import matches each row against previously saved refuelings by local date,
liters and odometer reading. If an odometer reading is missing, it compares
trip distances. If a match is ambiguous, correct the mileage and retry the
import. A match keeps
the stored time and existing inputs, fills missing details such as the receipt
total or tank status and recalculates sensor values. Reimporting a CSV can add
the tank status to older entries that lack it. The result shows the number of entries
added, updated and left unchanged.

The import uses Home Assistant's time zone. When a remark contains no time,
the import assigns times at one-minute intervals
starting at noon, adjusted to preserve odometer order. If an import fails,
correct the file and upload it again.

### Convert gas volume and energy

To calculate energy from a gas meter, multiply the difference between two
readings by the calorific value and the volume correction factor.

**Energy (kWh) = gas consumption (m³) × calorific value (kWh/m³) × volume correction factor**

The calorific value depends on the gas composition and can change over time.
The volume correction factor adjusts the measured volume to standard conditions
using pressure and temperature.
Use the factors from your gas bill for the relevant period.

Enter both values when setting up a gas meter or later under **Reconfigure**.
The editable defaults of `11.0 kWh/m³` and `0.95` give an estimate of
`10.45 kWh` per measured cubic meter. For example, `100 m³` gives `1,045 kWh`
with those values.

When you choose a CSV unit that converts between volume and energy, a manual
meter export uses that meter's settings. You can enter the factors during a
CSV import or an external statistics export. One pair of factors applies to
the whole CSV. The integration stores readings in the meter's chosen unit.

## Energy Dashboard

Use the meter sensor from the device page, such as `sensor.water_meter`, in
**History** and under **Settings > Dashboards > Energy**. **Open consumption
history** on the meter's management page opens History for the full reading
period. History shows the calculated register at each hour's end, and the
Energy Dashboard uses the hourly consumption from those same readings.

After an update, existing Energy Dashboard sources with a
`manual_energy_metering:` ID are switched to the corresponding entity once
its statistics are available. The integration continues to update the legacy
IDs for existing references such as statistics cards. Dashboard references
follow entity ID changes. If recording is disabled for an existing source, the
dashboard returns to its legacy statistic and switches back once the entity's
history is available again.

Each secondary entity has a copyable statistic ID. Conversion between gas
volume and energy uses the meter's calorific value and volume correction factor.
Changes to either factor recalculate the affected history. Clearing a unit's
checkbox removes its sensor and derived hourly statistic. Enabling it again
rebuilds the statistic from the stored readings.
If an enabled secondary unit cannot represent an hourly value, its affected
hour has no numeric statistic. The primary readings and statistics continue
to update in the meter's original unit.

Between two readings, the difference is distributed proportionally to the
actual elapsed time across hourly intervals. Partial hours receive the
corresponding proportion of consumption. No consumption is extrapolated before
the first or after the last reading.

### Example with gas readings in m³ and consumption in kWh

1. Create the gas meter with `m³` as its primary unit and enter the values
   shown on the physical meter, such as `1200 m³` and `1205 m³` on
   successive readings.
2. On the meter's management page, enable `kWh` under **Secondary entities**.
   The table shows converted values alongside the entered readings. Copy the
   statistic ID for `kWh`.
3. Select that statistic for gas consumption under **Settings > Dashboards >
   Energy**. With the default calorific value and volume correction factor
   described above, the difference of `5 m³` represents `52.25 kWh` of
   consumption. Continue entering readings in `m³`.

## Dashboard card

The **Manual Energy Metering** dashboard card lets you enter a reading directly
from a dashboard. Add it through **Edit dashboard > Add card > Manual Energy
Metering** and select the primary meter entity.

The card editor can show or hide the photo buttons independently of the other
card content and independently of whether a provider is configured.

### Photo recognition

Photo recognition is configured separately for each meter. Configure it while
creating the meter or later under **Settings > Devices & services > Manual
Energy Metering > Reconfigure**.

Enter the address of an OpenAI-compatible vision provider, such as
`http://192.168.1.10:11434` for Ollama, and an API token if the provider requires
one. Model and prompt are prefilled and can be adjusted for each meter. Image
compression can also be enabled or disabled per meter.

For **Upload photo**, choose **Date only** or **Date and meter reading** in the
dashboard card. The browser remembers your choice for each meter across page
reloads. **Date only** reads the capture date and time from the photo metadata
in your browser. If the metadata is missing, the form keeps its current date and
time. Enter the meter reading manually. Without a configured provider, the
switch is disabled and uploads use **Date only**.

**Date and meter reading** and **Take photo** send the image to the configured
provider for recognition. The integration does not store it permanently. The
provider may apply its own storage and privacy policy. The progress bar shows
the current recognition stage and marks the last reached stage if an error
occurs. For an uploaded photo, the capture time is used when available.
Otherwise, the form uses the current time.

Review the reading and date, then select **Add reading** to save the record.

The integration includes the card and registers it automatically. Reload the
browser if the card is missing from the card picker after setup. After an
integration update, fully restart Home Assistant first.

## Timestamps and entity history

`recent_readings` and `last_reading_timestamp` are attributes of the
respective sensor entity, not separate menu items. You can find them as follows:

1. Open **Developer tools > States**.
2. Find the meter sensor entity, for example `sensor.water_meter`.
3. Open or expand the entity and inspect its state attributes.

`recent_readings` contains the 50 most recent readings, including their values
and stored reading times. `last_reading_timestamp` contains the time of the
latest reading.

Home Assistant stores all readings internally in a file at
`<configuration_directory>/.storage/manual_energy_metering.<internal_meter_id>`.
The `.storage` directory is hidden and belongs to the internal data storage of
Home Assistant. During normal use, this file does not need to and should not be
opened or edited manually.

The meter builds its History graph and Energy Dashboard statistics from the
saved reading times. For these entities, the integration replaces the
automatically recorded state history with the calculated hourly curve.

## Examples

A water meter with a reading of `1 L` on January 1 at 00:00 and a reading of
`25 L` on January 2 at 00:00 produces 24 hourly values of `1 L` each.

For an electricity meter with a reading of `1000 kWh` on January 1 at 00:00
and a reading of `9760 kWh` on January 1 of the following year, the daily
consumption is
`24 kWh = (9760 kWh - 1000 kWh) / 365 days`, or `1 kWh` per hour.

## License

This project is released under the [MIT License](LICENSE). In particular, the
license permits private and commercial use, modification, further development,
and redistribution. The copyright notice and license text must be retained in
copies or substantial portions of the software.

Parts of this project were created with the assistance of generative AI,
including OpenAI Codex, and subsequently reviewed and revised by a human. This
does not impose any additional restrictions beyond the MIT License.
