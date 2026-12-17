# TODO

## HW

- Try a nextpnr-xilinx build once the chip database is installed
- Optional 200 MHz demux mode on 8 channels (IDDR or MMCM)
- Run-length encoding for long, sparse captures
- SPI / I2C bridge modes alongside the UART bridge
- RTS/CTS flow control on spare Pmod pins for the serial bridge

## Host

- Verify on hardware with PulseView (`ols` driver)
- Verify the serial bridge on hardware (`la.py serial`, picocom at 4 Mbaud,
  break handling through the FT2232)
