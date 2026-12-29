# Phase 7D · Two independent 16×2 LCDs

Target: NUCLEO-F103RB, MB1136, as selected in Miniproj.ioc. Verify the actual board label first. The F401RE picture is not a project configuration. See ST UM1724 table 27 for CN10. The original USART1, TIM2, TIM3, ultrasonic, IR and servo configuration stays unchanged. Reserve the four previously unused pins below. The driver configures them directly as open-drain GPIO. Do not enable alternate hardware I2C functions on them.

| CN10 position | STM32 pin | Function |
|---|---|---|
| 3 | PB8 | Entrance SCL |
| 5 | PB9 | Entrance SDA |
| 4 | PC6 | Exit SCL |
| 6 | PC5 | Exit SDA |

Pins 3 and 4 form one row. Pins 5 and 6 are directly below. Identify pin 1 by the header marker. Use four independent bidirectional I2C level-shifter channels between the four MCU pins and the four LCD signals for 5 V backpacks. LV goes to 3.3 V, HV to the regulated 5 V display supply, with common GND. Provide pull-ups to the correct rail on each side (often onboard). Never feed 5 V pull-ups into the 3.3 V side. Power each LCD from its rated supply, never from a GPIO. Connect with power off. Keep wires short.

The default 7-bit address is 0x27 on both independent software buses. Verify each backpack separately with an I2C scanner. Adjust ENTRY_ADDR and EXIT_ADDR in parking_lcd.h if necessary. Do not shift the 7-bit address yourself. Check PCF8574 mapping P0 RS, P1 RW, P2 E, P3 active-high backlight, P4–P7 data. Adjust contrast. Each display retries after a missing acknowledgement.

## Install on a bench with barriers secured

1. Back up the current firmware and project. Keep the existing CubeIDE project, main.c, clock, interrupts, app.h and Miniproj.ioc. Copy stm32/app.c to Core/Src and stm32/parking_lcd.h to Core/Inc, replacing the previous app.c. Check App_Run() is called once after initialization. The standalone app(2).c threshold of 10 cm is used. The ZIP copy used 5 cm. Set OCCUPIED_CM for the actual model. Clean, build and flash. This is a source update, not a complete CubeIDE project.
2. In the existing Nios II project replace the previous main source with nios/nios_main.c. Check all Qsys base addresses and the 115200 8N1 UARTs. Rebuild and load with the matching FPGA design.
3. Open esp32_parking/esp32_parking.ino in Arduino IDE. Keep parking_secrets.h private alongside it, with WIFI_SSID, WIFI_PASS, SERVER_URL (http://LAPTOP_IP:5051/esp) and ESP_KEY matching the laptop. Use the signed sketch, not the old X-Key version. Build and flash.
4. Run the matching Phase 7D server in ESP32 Wi-Fi mode. Confirm Synced. No extra Arduino LCD library required. Check both displays separately before enabling motion. If returning to an earlier version, restore the matching firmware set.

## Expected checks

- Standby shows Available: n/4 at entry and EXIT GATE at exit. Verify all four sensors. IR1 shows Welcome / Please Wait, the commanded gate-open state shows Please Proceed, and zero available spaces with a closed gate shows Parking Full.
- IR2 shows Checking Fee. Verify a paid checkout against the website in both billing modes. Payment Successful is shown while authorized, with a target minimum of three seconds measured at the server. A zero-balance checkout shows Free Parking / RM 0.00 instead.
- After confirmed session completion, Thank You appears for five seconds with a one-character pan of SEE YOU NEXT TIME. A new arrival interrupts the farewell. Very short events may be missed between packets. No PIN, plate or QR prompts are displayed.
- Check cancellation, reset, simultaneous arrivals, network loss and reconnect. Lost signed updates for over four seconds show System Offline. Test missing LCDs independently and verify sensing and gate timing remain acceptable. Never use the display as a physical gate interlock.

## Protocol

The original signed command body is unchanged. X-LCD plus X-LCD-Signature bind each LCD frame to the signed exchange using the same nonce and client prefix with a separate lcd: domain. The ESP32 forwards only validated display strings. Nios forwards one outstanding frame before the next G poll. The STM32 treats L lines separately from G commands. L:I idle, L:W wait, L:F followed by eight digits in sen, L:Z free, L:P paid, L:T farewell, L:E unavailable. UART messages end in LF. No display code grants access.
