"""Constants of the IServ Elternbriefe integration."""

from datetime import timedelta
import logging

DOMAIN = "iserv_elternbriefe"
LOGGER = logging.getLogger(__package__)

UPDATE_INTERVAL = timedelta(hours=1)

# Event fired once per new letter (a letter to several children fires once)
EVENT_NEW_LETTER = f"{DOMAIN}_neuer_brief"

# Only letters published within this time fire the event; older ones are only
# remembered (otherwise the first update would announce every old letter).
MAX_EVENT_AGE = timedelta(days=14)

# Pause between two letter pages when many are fetched at once (first update)
DETAIL_PAUSE_SECONDS = 0.5

# Folder below the local media folder for downloaded attachments
MEDIA_FOLDER = DOMAIN

STORAGE_VERSION = 1

# Number of letters in the attribute list of the newest-letter sensor
RECENT_LETTERS = 10
