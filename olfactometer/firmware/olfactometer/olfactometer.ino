// Author: Tom O'Connell <tom.oconn3ll@gmail.com>


#define USE_MESSAGE_NUMS

// NOTE: DEBUG_PRINTS is defined in ./upload.py and ./olfactometer.py if you
// pass the -g (--arduino-debug-prints) option. Uncomment this if you would like
// to enable debug prints, compiling yourself with some other build system.
//#define DEBUG_PRINTS

// NOTE: DRIVER_BOARD is defined by ./upload.py when building for the mixing-olfactometer
// driver board (found by its USB serial number), which adds code for its extra hardware.
//#define DRIVER_BOARD

#ifdef OLFACTOMETER_VERSION_STR
// Since I couldn't figure out any combination of single / double quotes /
// escape characters that would let me set an arbitrary string in arduino-cli
// extra_flags argument.
// https://stackoverflow.com/questions/2410976
#define STRINGIZE(x) #x
#define STRINGIZE_VALUE_OF(x) STRINGIZE(x)
const char *version_str = STRINGIZE_VALUE_OF(OLFACTOMETER_VERSION_STR);
#else
const char *version_str = "-DOLFACTOMETER_VERSION_STR not set";
#endif

#include <avr/wdt.h>

// Using my fork of https://github.com/eric-wieser/nanopb-arduino
#include <pb_arduino.h>

#include "olf.pb.h"


#ifdef PB_ENABLE_MALLOC
#error I do not want nanopb malloc enabled
#endif


//uint8_t buffer[128];

void software_reset() {
    Serial.flush();
    Serial.end();
    wdt_enable(WDTO_1S);
    while (true) {}
}

bool no_ack = false;
uint8_t expected_msg_num = 0;
void decode(pb_istream_t *stream, const pb_msgdesc_t *fields, void *dest_struct) {
    bool status;
    // This PB_DECODE_DELIMITED option expects a varint encoded message size
    // first, and uses that to determine how many bytes it needs to read.
    status = pb_decode_ex(stream, fields, dest_struct, PB_DECODE_DELIMITED);

    if (!status) {
        Serial.print("Decoding failed: ");
        Serial.println(PB_GET_ERROR(stream));
        software_reset();
    }

    while (Serial.available() < 2) { };
    uint8_t high = Serial.read();
    uint8_t low = Serial.read();
    uint16_t target_crc = high << 8 | low;

    bool good = crc_good(target_crc);
    
    if (! good) {
        Serial.println("CRC mismatch");
        software_reset();
    }

    // This doesn't actually seem to change the amount of time I need to sleep
    // on the Python side for `ser.reset_input_buffer()` to work, but it still
    // feels like there might be some cases where it does help.
    // Didn't work (to stop the commented crc debug prints from interfering).
    // To try to give the pyserial side a better chance of
    // `ser.reset_input_buffer()` success in just getting the next byte...
    #ifdef DEBUG_PRINTS
    Serial.flush();
    #endif

    #ifdef USE_MESSAGE_NUMS
    if (fields == Settings_fields) {
        no_ack = ((Settings *) dest_struct)->no_ack;
    }
    while (Serial.available() < 1) {};
    uint8_t msg_num = Serial.read();

    if (! no_ack) {
        // Acknowledging before erring, because Python code is reading one byte
        // here.
        Serial.write(msg_num);
        Serial.flush();
    }

    if (msg_num != expected_msg_num) {
        Serial.print("msg_num mistmatch. got: ");
        Serial.print(msg_num);
        Serial.print(", expected: ");
        Serial.println(expected_msg_num);
        software_reset();
    }
    expected_msg_num++;
    #endif

    init_crc();
}

pb_istream_s stream = as_pb_istream(Serial);

// Allocate space for the decoded message.
Settings settings = Settings_init_zero;
PinSequence pin_seq = PinSequence_init_zero;


bool follow_hardware_timing = false;

// This seems to be one of the availble interrupt pins on the Mega
const uint8_t external_timing_pin = 20;

const uint8_t external_timing_interrupt = digitalPinToInterrupt(
  external_timing_pin
);

// For each of these pins, 0 = disabled. Can be set in settings.
uint8_t balance_pin = 0;
// Mirrors pulse timing of currently active valve. For recording timing this
// firmware produces (without knowing which pin it was pulsing).
uint8_t timing_output_pin = 0;

uint8_t recording_indicator_pin = 0;

// Analog input. Only read, so not among the reserved (digital) pins below.
uint8_t pressure_pin = 0;


#ifdef DRIVER_BOARD
// What all the valves draw together: 4 V per A (so ~23 counts for one 24 V, 0.67 W
// valve). See mixing-olfactometer/electronics/README.md, "The valves' current".
const uint8_t valve_current_pin = A2;
// How long after valves switch on to read it (it follows the current within ~1 ms).
const unsigned long CURRENT_SETTLE_US = 5000;
// A sixth of the valves' supply.
const uint8_t valve_supply_pin = A3;
// High while the valve fuses' double current limit is on (12 V supply, or JP17 closed).
const uint8_t double_limit_pin = A11;
// A8 to A10 (PK0 to PK2) are low while the fuse of valve driver 1 to 3 limits the current
// or is off. Latched by a pin change interrupt, to catch short faults.
const uint8_t FUSE_FAULT_MASK = 0x07;
volatile uint8_t fuse_faults = 0;

ISR(PCINT2_vect) {
    fuse_faults |= ~PINK & FUSE_FAULT_MASK;
}

// Returns bits of fuses that faulted since the last call (or are now), and clears them.
uint8_t take_fuse_faults(bool include_now) {
    noInterrupts();
    uint8_t f = fuse_faults;
    fuse_faults = 0;
    interrupts();
    if (include_now) {
        f |= ~PINK & FUSE_FAULT_MASK;
    }
    return f;
}

// Prints "supply: <A3 reading> <1 if double limit on, else 0>", and starts latching
// fuse faults (each fuse's fault output is also low for a moment as the supply comes on,
// which is not counted).
void start_supply_monitor() {
    Serial.print("supply: ");
    Serial.print(analogRead(valve_supply_pin));
    Serial.print(" ");
    Serial.println(digitalRead(double_limit_pin));

    PCMSK2 |= FUSE_FAULT_MASK;
    PCIFR = _BV(PCIF2);
    fuse_faults = 0;
    PCICR |= _BV(PCIE2);
}

void print_fuse_faults() {
    Serial.print("fuses: ");
    Serial.println(take_fuse_faults(true));
}

uint8_t reserved_pins[] = {0, 1, valve_current_pin, valve_supply_pin, A8, A9, A10,
    double_limit_pin
};
#else
uint8_t reserved_pins[] = {0, 1};
#endif

bool pin_is_reserved(uint8_t pin) {
    if (balance_pin && pin == balance_pin) {
        return true;
    }
    if (follow_hardware_timing && pin == external_timing_pin) {
        return true;
    }
    if (timing_output_pin && pin == timing_output_pin) {
        return true;
    }
    if (recording_indicator_pin && pin == recording_indicator_pin) {
        return true;
    }
    for (uint8_t i=0; i<sizeof reserved_pins/sizeof reserved_pins[0]; i++) {
        if (pin == reserved_pins[i]) {
            return true;
        }
    }
    return false;
}

inline void digital_write_pin_group(PinGroup *group, bool state) {
    // uint8_t max >> 8 (max pins_count defined in olf.options)
    for (uint8_t i=0; i<group->pins_count; i++) {
        digitalWrite(group->pins[i], state);
    }
}

inline void digital_write_pin_group_balance_and_timing(PinGroup *group, bool state) {
    digital_write_pin_group(group, state);

    if (balance_pin) {
        digitalWrite(balance_pin, state);
    }
    if (timing_output_pin) {
        digitalWrite(timing_output_pin, state);
    }
}

volatile uint8_t pin_seq_idx = 0;
volatile bool isr_err = false;
// Expecting the first CHANGE on external_timing_pin to be RISING.
volatile bool last_state = LOW;

volatile uint8_t isr_count = 0;

void external_timing_isr() {
    // Reading the pin to determine whether it was a RISING or FALLING edge
    // from: https://forum.arduino.cc/index.php?topic=521547.0
    bool curr_state = digitalRead(external_timing_pin);

    isr_count++;

    if (curr_state == last_state) {
        isr_err = true;
        detachInterrupt(external_timing_interrupt);
        return;
    }

    // pin_seq is only written (in setup) before the interrupt is attached, so it does not
    // need to be volatile. State the ISR modifies (pin_seq_idx, etc) is volatile above.
    PinGroup group = pin_seq.pin_groups[pin_seq_idx];

    digital_write_pin_group_balance_and_timing(&group, curr_state);

    if (curr_state == LOW) {
        pin_seq_idx++;
    }
    last_state = curr_state;
    if (pin_seq_idx == pin_seq.pin_groups_count) {
        detachInterrupt(external_timing_interrupt);
    }
}

void print_pin_group(PinGroup *group) {
    uint8_t pin;
    for (uint8_t i=0; i<group->pins_count; i++) {
        pin = group->pins[i];
        Serial.print(pin);
        if (i < group->pins_count - 1) {
          Serial.print(",");
        }
    }
}

void print_trial_status(uint16_t trial, PinGroup *group) {
    Serial.print("trial: ");
    Serial.print(trial);
    Serial.print(", pin(s): ");
    print_pin_group(group);
    Serial.println();
}

void finish() {
    Serial.println("Finished");
    software_reset();
}

// last_change_us is global so each interval is timed from the end of the last one (not
// from this call), so time spent writing pins / printing between waits does not add
// up. Unsigned subtraction keeps this correct across micros() wraparound.
unsigned long last_change_us = micros();
inline void busy_wait_us(unsigned long interval_us) {
    while (micros() - last_change_us < interval_us);
    last_change_us = micros();
}

// Enough to print a line of pressure data (<50 characters, at ~87us each), so that
// valve timing is always left to a final `busy_wait_us` call.
const unsigned long PRESSURE_MARGIN_US = 10000;

// Like `busy_wait_us` (which still handles the end of the interval), but if a pressure
// sensor is configured, also averages it and prints the result:
// "pressure: <trial> <1=during pulse, 0=after> <mean> <min> <max> <number of samples>"
void busy_wait_us_and_measure_pressure(unsigned long interval_us, uint16_t trial,
    bool is_pulse) {

    if (pressure_pin && interval_us > PRESSURE_MARGIN_US) {
        unsigned long stop_us = interval_us - PRESSURE_MARGIN_US;
        unsigned long settle_us = settings.pressure_settle_us;
        unsigned long elapsed_us;
        // At <= 1 sample per ms, can not overflow within the range of micros().
        unsigned long sum = 0;
        unsigned long n = 0;
        uint16_t lowest = 1023;
        uint16_t highest = 0;

        while ((elapsed_us = micros() - last_change_us) < stop_us) {
            if (elapsed_us < settle_us) {
                continue;
            }
            uint16_t x = analogRead(pressure_pin);
            sum += x;
            n++;
            lowest = min(lowest, x);
            highest = max(highest, x);
            delayMicroseconds(900);
        }

        if (n > 0) {
            Serial.print("pressure: ");
            Serial.print(trial);
            Serial.print(is_pulse ? " 1 " : " 0 ");
            Serial.print((float) sum / n);
            Serial.print(" ");
            Serial.print(lowest);
            Serial.print(" ");
            Serial.print(highest);
            Serial.print(" ");
            Serial.println(n);
        }
    }
    busy_wait_us(interval_us);
}

const unsigned long TRACE_INTERVAL_US = 1000;
const uint8_t TRACE_LINE_SAMPLES = 32;

// Like `busy_wait_us`, but also prints the pressure sensor value every
// TRACE_INTERVAL_US, in lines with up to TRACE_LINE_SAMPLES of them:
// "trace: <trial> <phase> <index of first sample> <samples> <number of samples>"
//
// phase is 0 before the pulse, 1 during it, and 2 after it. Index * TRACE_INTERVAL_US is
// the time since the start of the phase. Each sample is two characters, with 5 bits
// each (added to '0'), to not fill the serial buffer (as then prints would block).
void busy_wait_us_and_trace_pressure(unsigned long interval_us, uint16_t trial,
    uint8_t phase) {

    // Not always 0 at the start of the first trial, which is timed from power on.
    unsigned long i = (micros() - last_change_us) / TRACE_INTERVAL_US;
    uint8_t n = 0;
    // Leaves at least one interval after the last sample, to print before valves switch.
    while ((i + 1) * TRACE_INTERVAL_US <= interval_us) {
        while (micros() - last_change_us < i * TRACE_INTERVAL_US);
        uint16_t x = analogRead(pressure_pin);

        if (n == 0) {
            Serial.print("trace: ");
            Serial.print(trial);
            Serial.print(" ");
            Serial.print(phase);
            Serial.print(" ");
            Serial.print(i);
            Serial.print(" ");
        }
        Serial.write((uint8_t) ('0' + (x >> 5)));
        Serial.write((uint8_t) ('0' + (x & 31)));
        i++;
        n++;

        if (n == TRACE_LINE_SAMPLES || (i + 1) * TRACE_INTERVAL_US > interval_us) {
            Serial.print(" ");
            Serial.println(n);
            n = 0;
        }
    }
    busy_wait_us(interval_us);
}

#ifdef DRIVER_BOARD
uint16_t current_before = 0;

// Waits until CURRENT_SETTLE_US after valves switched on, and prints
// "current: <trial> <reading with valves off> <reading with them on> <supply reading>
// <bits of fuses that faulted since the last line, or now>". The reading with valves on
// is -1 if they stay on for less than twice CURRENT_SETTLE_US (and then this does not
// wait).
void measure_valve_current(uint16_t trial, unsigned long on_us) {
    int16_t x = -1;
    if (on_us >= 2 * CURRENT_SETTLE_US) {
        while (micros() - last_change_us < CURRENT_SETTLE_US);
        x = analogRead(valve_current_pin);
    }
    uint16_t supply = analogRead(valve_supply_pin);
    Serial.print("current: ");
    Serial.print(trial);
    Serial.print(" ");
    Serial.print(current_before);
    Serial.print(" ");
    Serial.print(x);
    Serial.print(" ");
    Serial.print(supply);
    Serial.print(" ");
    Serial.println(take_fuse_faults(true));
}
#endif

void run_sequence() {
    if (recording_indicator_pin) {
        digitalWrite(recording_indicator_pin, HIGH);
    }

    unsigned long pre_pulse_us = settings.control.timing.pre_pulse_us;
    unsigned long pulse_us = settings.control.timing.pulse_us;
    unsigned long post_pulse_us = settings.control.timing.post_pulse_us;

    // Optional. Should default to 0 if not specified in Python.
    unsigned long pulse_train_on_us = settings.control.timing.pulse_train_on_us;
    unsigned long pulse_train_off_us = settings.control.timing.pulse_train_off_us;

    bool using_pulse_train = (pulse_train_on_us > 0) && (pulse_train_off_us > 0);

    #ifdef DEBUG_PRINTS
    Serial.print("pre_pulse_us: ");
    Serial.print(pre_pulse_us);
    Serial.print(", pulse_us: ");
    Serial.print(pulse_us);
    Serial.print(", post_pulse_us: ");
    Serial.println(post_pulse_us);
    #endif

    bool tracing = settings.pressure_trace && pressure_pin && !using_pulse_train;

    PinGroup group;
    uint8_t pin;
    for (uint16_t i=0; i<pin_seq.pin_groups_count; i++) {
        group = pin_seq.pin_groups[i];

        print_trial_status(i + 1, &group);

        #ifdef DRIVER_BOARD
        // Valves have been off since the last trial's pulse.
        current_before = analogRead(valve_current_pin);
        #endif

        if (tracing) {
            busy_wait_us_and_trace_pressure(pre_pulse_us, i + 1, 0);
        } else {
            busy_wait_us(pre_pulse_us);
        }

        if (using_pulse_train) {
            unsigned long pulse_start_us = micros();
            // May often exceed pulse_us by up to about one of these cycles.
            while (micros() - pulse_start_us < pulse_us) {
                digital_write_pin_group_balance_and_timing(&group, HIGH);
                #ifdef DRIVER_BOARD
                if (micros() - pulse_start_us < pulse_train_on_us) {
                    measure_valve_current(i + 1, pulse_train_on_us);
                }
                #endif
                busy_wait_us(pulse_train_on_us);
                digital_write_pin_group_balance_and_timing(&group, LOW);
                busy_wait_us(pulse_train_off_us);
            }
        } else {
            digital_write_pin_group_balance_and_timing(&group, HIGH);
            if (tracing) {
                // (not measuring current, which would leave a gap in the trace)
                busy_wait_us_and_trace_pressure(pulse_us, i + 1, 1);
            } else {
                #ifdef DRIVER_BOARD
                measure_valve_current(i + 1, pulse_us);
                #endif
                busy_wait_us_and_measure_pressure(pulse_us, i + 1, true);
            }
            digital_write_pin_group_balance_and_timing(&group, LOW);
        }

        if (using_pulse_train) {
            busy_wait_us(post_pulse_us);
        } else if (tracing) {
            busy_wait_us_and_trace_pressure(post_pulse_us, i + 1, 2);
        } else {
            busy_wait_us_and_measure_pressure(post_pulse_us, i + 1, false);
        }
    }

    #ifdef DRIVER_BOARD
    // (any faults after the last trial's line, or during a pressure trace)
    print_fuse_faults();
    #endif

    // recording_indicator_pin should not be a pin the bootloader drives (e.g. 13, the LED),
    // or resets would look like recording triggers.
    if (recording_indicator_pin) {
        digitalWrite(recording_indicator_pin, LOW);
    }

    finish();
}

// One per possible value of the uint8_t pins (PinGroup.pins int_size:IS_8 in olf.options).
const uint16_t MAX_NUM_PINS = 256;
bool unique_output_pins[MAX_NUM_PINS];

void setup() {
    // Some other code added a delay after this, but I can't see why that'd be
    // necessary...
    // https://www.codeproject.com/articles/1012319/arduino-software-reset
    wdt_disable();

    // Hack: drives some pins used as recording_indicator_pin / timing_output_pin on our rigs
    // (e.g. 33 upstairs) LOW before Settings arrive, since floating inputs (~1-2V) can
    // trigger ThorSync recording. Only remove after testing on those rigs. NOTE: this also
    // drives pin 20 (external_timing_pin), which would fight an external timing source
    // until Settings are decoded.
    pinMode(20, OUTPUT);
    pinMode(21, OUTPUT);
    pinMode(30, OUTPUT);
    pinMode(33, OUTPUT);
    pinMode(35, OUTPUT);
    pinMode(37, OUTPUT);
    digitalWrite(20, LOW);
    digitalWrite(21, LOW);
    digitalWrite(30, LOW);
    digitalWrite(33, LOW);
    digitalWrite(35, LOW);
    digitalWrite(37, LOW);

    // Other candidate rates: 38400, 57600, 115200 (max)
    Serial.begin(115200);
    Serial.println(version_str);

    // If `i` is of type uint8_t, with MAX_NUM_PINS == 256, this seems to not
    // terminate (presumably because wraparound at the very last i++ (when loop
    // should be broken out of, without any more executions of body).
    for (uint16_t i=0; i<MAX_NUM_PINS; i++) {
      unique_output_pins[i] = false;
    }

    while (Serial.available() < 1) {};
    decode(&stream, Settings_fields, &settings);

    balance_pin = settings.balance_pin;
    timing_output_pin = settings.timing_output_pin;
    recording_indicator_pin = settings.recording_indicator_pin;
    pressure_pin = settings.pressure_pin;

    if (settings.which_control == Settings_follow_hardware_timing_tag) {
        follow_hardware_timing = settings.control.follow_hardware_timing;

        #ifdef DEBUG_PRINTS
        Serial.println("settings.control == follow_hardware_timing");

        Serial.print("settings.control.follow_hardware_timing: ");
        Serial.println(follow_hardware_timing);
        #endif

        if (! follow_hardware_timing) {
            // Since settings.which_control already indicated we don't have
            // timing information here, which we'd need if we weren't following
            // external timing.
            Serial.println(
                "follow_hardware_timing should be true if specified"
            );
            software_reset();
        }

    } else if (settings.which_control == Settings_timing_tag) {
        #ifdef DEBUG_PRINTS
        Serial.println("settings.control == timing");
        #endif

    } else {
        Serial.print("settings.which_control had bad value");
        software_reset();
    }

    while (Serial.available() < 1) {};
    // delay a short while for it to fill up?
    decode(&stream, PinSequence_fields, &pin_seq);

    // Reading this way depends on olf.options specifying max_count:<x> for
    // PulseSequence.pin_groups and NOT specifying fixed_count:true (in which
    // case we would not have the count, I think).
    // uint16_t for `i` because uint8_t would wraparound right before loop
    // termination if max_count == 256, and an array of full length sent.
    PinGroup group;
    uint8_t pin;
    for (uint16_t i=0; i<pin_seq.pin_groups_count; i++) {
        group = pin_seq.pin_groups[i];
        #ifdef DEBUG_PRINTS
        Serial.print("i: ");
        Serial.print(i);
        Serial.print(", pin_seq.pin_groups[i]: ");
        print_pin_group(&group);
        Serial.println();
        #endif
        for (uint8_t j=0; j<group.pins_count; j++) {
            pin = group.pins[j];
            if (pin_is_reserved(pin)) {
                Serial.print("pin ");
                Serial.print(pin);
                Serial.println(" is reserved!");
                software_reset();
            }
            unique_output_pins[pin] = true;
            #ifdef DEBUG_PRINTS
            #endif
        }
    }

    #ifdef DEBUG_PRINTS
    Serial.println("unique output pins:");
    #endif
    for (uint16_t i=0; i<MAX_NUM_PINS; i++) {
        if (unique_output_pins[i]) {
            pinMode(i, OUTPUT);
            digitalWrite(i, LOW);
            #ifdef DEBUG_PRINTS
            Serial.println(i);
            #endif
        }
    }

    if (balance_pin) {
        pinMode(balance_pin, OUTPUT);
    }
    if (timing_output_pin) {
        pinMode(timing_output_pin, OUTPUT);
    }
    if (recording_indicator_pin) {
        pinMode(recording_indicator_pin, OUTPUT);
        digitalWrite(recording_indicator_pin, LOW);
    }

    #ifdef DRIVER_BOARD
    start_supply_monitor();
    #endif

    if (follow_hardware_timing) {
        pinMode(external_timing_pin, INPUT);

        attachInterrupt(external_timing_interrupt, external_timing_isr, CHANGE);
    }

    if (! follow_hardware_timing) {
        // This ultimately calls finish(), which in turn initiates the watchdog
        // timer based reset, so loop() (and other code below this call) will
        // not be reached, as intended.
        run_sequence();
    }
}

int last_isr_count = -1;
void loop() {
    PinGroup group;

    if (isr_err) {
        Serial.println("ISR error!");
        software_reset();
    }
    #ifdef DRIVER_BOARD
    if (fuse_faults) {
        Serial.print("fuses: ");
        Serial.println(take_fuse_faults(false));
    }
    #endif
    if (last_isr_count < isr_count) {
        group = pin_seq.pin_groups[pin_seq_idx];
        if (isr_count % 2 == 1) {
          print_trial_status(isr_count / 2 + 1, &group);
        }
        #ifdef DEBUG_PRINTS
        Serial.print("pin_seq_idx: ");
        Serial.println(pin_seq_idx);
        Serial.print("pin_seq.pin_groups[pin_seq_idx]: ");
        print_pin_group(&group);
        Serial.println();
        Serial.print("isr_count: ");
        Serial.println(isr_count);
        Serial.print("last_state: ");
        Serial.println(last_state);
        Serial.println();
        #endif
        last_isr_count = isr_count;
    }
    if (pin_seq_idx == pin_seq.pin_groups_count) {
        // Mainly to deal w/ the timing output pin (seemingly) going high after the
        // reset (none of the valve pins do), on an Arduino Mega. Only in the
        // follow_hardware_timing case.
        delay(18000);
        finish();
    }
    // for testing ISR with just one arduino (connect 3<->external_timing_pin)
    /*
    digitalWrite(3, HIGH);
    delay(2000);
    digitalWrite(3, LOW);
    delay(4000);
    */
}

