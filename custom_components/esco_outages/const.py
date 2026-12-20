"""ESCO outage schedule settings."""
DOMAIN = "esco_outages"
URL = "https://www.esco.kr.ua/outages.php"
LINES = ("1.1", "1.2", "2.1", "2.2", "3.1", "3.2", "4.1", "4.2", "5.1", "5.2", "6.1", "6.2")
INTERVALS = (5, 10, 15, 30, 60)

# Real outage detection (power entity going unavailable/unknown).
OUTAGE_DELAY = 180      # seconds the entity must stay down before an outage is confirmed
HEARTBEAT = 300         # seconds between "tracker is alive" marks, used to find gaps in coverage
GAP_AFTER = 420         # a longer silence than this (HA stopped, option disabled) is a coverage gap
RETENTION_DAYS = 60     # how long finished outages and gaps are kept
MIN_LEFTOVER = 300      # seconds: shorter bits of a real outage sticking out of a planned window are ignored
MIN_COVERAGE = 1200     # seconds of real outage inside a planned window before the window counts as having happened
MIN_COVERAGE_SHARE = 0.5  # ...or this share of a shorter window, whichever is less (a 3-minute glitch is not an outage)

# Telling a dropped device from a Home Assistant that was stuck or restarting.
HA_SETTLE = 600         # seconds after a start, reload or stall of Home Assistant during which a drop is not trusted
WATCH_INTERVAL = 10     # seconds between checks that Home Assistant's event loop answers on time
STALL_LAG = 30          # a check this many seconds late means Home Assistant was stuck

# How the monitored entity reports a power outage (option `power_mode`).
MODE_UNAVAILABLE = "unavailable"  # the device goes unavailable/unknown without power, e.g. a Wi-Fi relay
MODE_SWITCH_ON = "switch_on"      # an explicit flag: on = outage, off = power present; unavailable = gap
POWER_MODES = (MODE_UNAVAILABLE, MODE_SWITCH_ON)
