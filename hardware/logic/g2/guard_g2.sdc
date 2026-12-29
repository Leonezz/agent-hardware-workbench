# 12 MHz Y820 on U850 P126. Review asynchronous SPI, CDC and board delays in TD before release.
create_clock -name clk -period 83.333 [get_ports {clk}]
