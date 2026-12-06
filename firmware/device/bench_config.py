"""Set these values from the actual assembly before testing optional loads."""

# Use 0x6B only after changing the IMU's SA0 strap in hardware.
# Use 0x6A to identify a known collision and block traffic to that address.
IMU_ADDRESS = None
PD_FITTED = False
MQ6_FITTED = False
MQ6_LOAD_OHMS = None
LED_COUNT = 0
