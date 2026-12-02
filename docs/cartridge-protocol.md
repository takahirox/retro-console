# Cartridge reader protocol v1

The Linux application is the SPI host. The future MCU owns cartridge identification, bus reads and a media-generation token. The same [reader client](../product/cartridge.py) uses spidev on the Pi and a simulated MCU inside QEMU. FC and SFC cartridge fixtures are complete, original ROM images. Their contents model emulator input and do not establish FC mapper timing or SFC bus behavior.

## Frame

All multibyte fields use network byte order. Each transaction is exactly 1,040 bytes.

| Bytes | Field |
| --- | --- |
| 2 | ASCII magic `RC` |
| 1 | Version `1` |
| 1 | Command or command with bit 7 set for a reply |
| 1 | Status. Requests use zero |
| 1 | Reserved. Must be zero |
| 4 | Sequence, echoed in the reply |
| 2 | Payload length, 0 through 1,024 |
| variable | Payload |
| 4 | IEEE CRC-32 over header and payload, as produced by zlib |
| remaining | Zero padding to 1,040 bytes |

The golden INFO request prefix is `52 43 01 01 00 00 00 00 00 01 00 00 1d 44 68 58` followed by zero padding. The client rejects bad magic, versions, padding, lengths, CRC, reply commands and sequence mismatches.

## Commands

- `0x01 INFO` has an empty request. A successful reply contains one byte for system (1 FC, 2 SFC), followed by 32-bit media token, 32-bit length and 32-bit full-image CRC. Length must be nonzero and at most 4 MiB + 512 bytes.
- `0x02 READ` sends the 32-bit media token, 32-bit offset and 16-bit count. Counts are 1 through 1,024 and the requested interval must fit the image. Success returns exactly that many bytes. A removal or insertion invalidates the token. The host discards a partial read on any error and verifies the full image CRC before loading the normal Rust core.

| Status | Meaning |
| --- | --- |
| 0 | OK |
| 1 | Empty slot |
| 2 | Unsupported media |
| 3 | Media changed |
| 4 | Invalid bounds |
| 5 | Invalid command or payload |

The client retries a transaction with the identical sequence for an empty or all-ones response up to a 150 ms deadline. The MCU should answer duplicates idempotently and return the latest complete reply for that sequence. Linux imposes a 120-second total read deadline, checked between transactions. At 1 MHz a maximum-size image needs roughly 77 seconds of wire time and turnaround before Linux overhead. Transport errors, integrity mismatches and unexpected statuses are reported to the operator. A retry of the whole read starts with a fresh INFO command.

## From simulated MCU to SPI

The spidev adapter selects mode 0, eight bits per word and 1 MHz. It writes one full request, releases chip select, waits 2 ms and reads the padded response in a separate transaction. The MCU must tri-state MISO appropriately, parse the first transaction and queue the response before the second. The all-zero or all-ones busy/floating responses are treated as no reply. Linux SPI I/O relies on the kernel driver's synchronous transfer timeout. The proposed clock, delay, chip-select polarity and read turnaround require validation with MCU hardware. Physical pin assignment, signal levels, card detection/power, FC mapper access and SFC data transfer are board/firmware follow-ups. [Linux spidev userspace interface](https://docs.kernel.org/spi/spidev.html)

With the test transport, attach an original fixture, eject or replace during reading, or inject a corrupted reply, wrong image CRC, unsupported type or timeout. The shared client sees the same wire bytes and errors. Run `PYTHONPATH=product:deploy python3 tests/protocol_checks.py` for the golden vectors and `tests/product_check.py` as documented in [validation results](validation-issue-7.md) for QEMU cases.
