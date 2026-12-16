// Author: Tom O'Connell <tom.oconn3ll@gmail.com>

// TODO TODO figure out how we can get python to insert something compile time
// preprocessor macro defined w/ compiler flag? (for git hash)

// TODO TODO use similar technique maybe to assign specific pins? and have a
// mapping of hardware targets to pin assignments (for things like interrupt
// pins and balance_pin, etc)
// TODO TODO or even specific physical olfactometers, as the construction
// varies...

// TODO maybe just use EEPROM for the above data though, and pass it through
// protobuf at init time (no-op if already set?)?

#define USE_MESSAGE_NUMS

// NOTE: DEBUG_PRINTS is defined in ./upload.py and ./olfactometer.py if you
// pass the -g (--arduino-debug-prints) option. Uncomment this if you would like
// to enable debug prints, compiling yourself with some other build system.
//#define DEBUG_PRINTS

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

// TODO are (any of) the arduino avrs / teensy cases where PB_NO_PACKED_STRUCTS
// is necessary? would it autodetect / warn?

// TODO check this actually would be defined here w/ some other things we
// expect to be enabled
#ifdef PB_ENABLE_MALLOC
#error I do not want nanopb malloc enabled
#endif

// TODO consider PB_WITHOUT_64BIT. drawbacks? appropriate err if i accidentally
// use a 64 bit type?

// TODO TODO maybe just convert all reads to a single buffer that i manage?
// (i'm assuming that might simplify non-blocking reading in the loop...)

//uint8_t buffer[128];

// TODO maybe just refactor code to not need this... then could keep Serial
// connection open, and not sure i can doing it this way.
void software_reset() {
    // TODO any point to this? will connection stay open and usable if i don't
    // close it? (don't see how it could...)
    Serial.flush();
    Serial.end();
    // TODO if i can find information clarifying how long my bootloaders take to
    // run, could decrease the timeout period to something lower. just want to
    // leave enough time to disable the WDT in setup (presumably it starts
    // counting ~powerup, while still in bootloader)
    wdt_enable(WDTO_1S);
    while (true) {}
}

bool no_ack = false;
uint8_t expected_msg_num = 0;
void decode(pb_istream_t *stream, const pb_msgdesc_t *fields, void *dest_struct) {
    // TODO can this just be called until it succeeds, or will buffers filled on
    // previous attempts be cleared at that point? (the latter is what i'd
    // assume...)
    bool status;
    // This PB_DECODE_DELIMITED option expects a varint encoded message size
    // first, and uses that to determine how many bytes it needs to read.
    status = pb_decode_ex(stream, fields, dest_struct, PB_DECODE_DELIMITED);

    if (!status) {
        Serial.print("Decoding failed: ");
        Serial.println(PB_GET_ERROR(stream));
        software_reset();
    }

    // TODO probably convert to just reading 2 bytes into array (or union w/
    // uint16_t?)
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
        // TODO need to cast the void dest_struct pointer to Settings first?
        no_ack = ((Settings *) dest_struct)->no_ack;
    }
    while (Serial.available() < 1) {};
    uint8_t msg_num = Serial.read();

    // TODO TODO why does ack seem necessary for second decode to work (and the
    // prints after it?). buffer overflow? some way to prevent this without
    // switching to a buffer i manage here? pyserial out_waiting useful,
    // if checked before each write?
    if (! no_ack) {
        // Acknowledging before erring, because Python code is reading one byte
        // here.
        Serial.write(msg_num);
        // TODO want this? timing important?
        Serial.flush();
    }

    if (msg_num != expected_msg_num) {
        Serial.print("msg_num mistmatch. got: ");
        Serial.print(msg_num);
        Serial.print(", expected: ");
        Serial.println(expected_msg_num);
        software_reset();
    }
    // TODO TODO test wraparound behavior
    expected_msg_num++;
    #endif

    init_crc();
}

// TODO are pb_istream_s and pb_istream_t interchangeable in this context?
// (the nanopb def specifies ..._t but nanopb-arduino returns ..._s here)
// (one does seem to be defined as the other, but why? why have 2?)
pb_istream_s stream = as_pb_istream(Serial);

// TODO maybe use *_init_default instead? (though i haven't yet seen a case
// where they were actually different...)
// Allocate space for the decoded message.
Settings settings = Settings_init_zero;
PinSequence pin_seq = PinSequence_init_zero;

// TODO TODO maybe implement timing with hardware timer interrupts (risk of
// missing serial data though?), and do the math in here to convert between
// ticks of timer and desired us pulse features.
// TODO + maybe err if requested pulse features differ from a multiple of this
// (or deviate by more than some tolerance from the a multiple)

// TODO if i'm not going to modify protobuf protocol + python side to specify
// interrupt pin from there, maybe add something for python to query reserved
// pins, for validation on that side? or just handle (as yet
// non-implemented...) error state somehow?
// might want to be able to query reserved pins anyway, unless it's always just
// {0,1} across all hardware targets (which are required for Serial)
bool follow_hardware_timing = false;

// TODO TODO also allow configuration at runtime... (as all pins should be...)
// This seems to be one of the availble interrupt pins on the Mega
// TODO same type of interrupt as we could achieve on 2/3 though?
const uint8_t external_timing_pin = 20;

// TODO what is appropriate type for this? (this seems to work, but maybe some
// would be out of bounds? (for some pins on some targets) maybe use larger?
// TODO const allowed for output of function call? (seems so)
const uint8_t external_timing_interrupt = digitalPinToInterrupt(
  external_timing_pin
);

// For each of these pins, 0 = disabled. Can be set in settings.
// TODO also enable it being high or low by default?
uint8_t balance_pin = 0;
// Mirrors pulse timing of currently active valve. For recording timing this
// firmware produces (without knowing which pin it was pulsing).
uint8_t timing_output_pin = 0;

uint8_t recording_indicator_pin = 0;

// Analog input. Only read, so not among the reserved (digital) pins below.
uint8_t pressure_pin = 0;


// TODO TODO also add an optional pin to signal the pin thats getting switched
// (as before)

uint8_t reserved_pins[] = {0, 1};

bool pin_is_reserved(uint8_t pin) {
    // TODO support disabling balance pin though...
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
// TODO does this need to be volatile if ONLY the ISR uses it?
// Expecting the first CHANGE on external_timing_pin to be RISING.
volatile bool last_state = LOW;

volatile uint8_t isr_count = 0;

// TODO TODO time this function to see if it's a reasonable length?
// (and what *is* a reasonable length? is there really any other code that can't
// be interruted by this?)
// TODO use a long loop in here (timed outside of an isr, where millis() and the
// like can be relied upon, for reference?) to check that the isr_err flag
// actually is set appropriately!
void external_timing_isr() {
    // Reading the pin to determine whether it was a RISING or FALLING edge
    // from: https://forum.arduino.cc/index.php?topic=521547.0
    bool curr_state = digitalRead(external_timing_pin);

    // TODO could compare this method w/ just assuming we start low
    // (maybe one read at beginning to confirm?) and toggling estimated
    // state at each subsequent change

    // TODO also compare to a rising and falling interrupt that disable
    // themselves and enable the other, as described here:
    // https://stackoverflow.com/questions/33380218

    isr_count++;

    // TODO is this equivalent to keeping counts of # rising edges and # of
    // falling edges and comparing those? maybe do that instead?
    if (curr_state == last_state) {
        isr_err = true;
        detachInterrupt(external_timing_interrupt);
        return;
    }

    // TODO maybe store a group that persists across ISR runs, that only this
    // ISR uses, and that udpates whenever pin_seq_idx changes?
    // (or just make it volatile and update in main loop, which i think might
    // already be checking something equivalent?)
    // (should save a tiny bit of time...)

    // TODO does pin_seq need to be marked volatile just b/c this isr READS it?
    // TODO TODO TODO seems like yes. fix!! (and look for others to fix)
    // https://stackoverflow.com/questions/55278198
    // (but maybe since pin_seq is only read before interrupts are enabled
    // and not updated again until after, it's actually ok??)
    PinGroup group = pin_seq.pin_groups[pin_seq_idx];

    digital_write_pin_group_balance_and_timing(&group, curr_state);

    if (curr_state == LOW) {
        pin_seq_idx++;
    }
    last_state = curr_state;
    // TODO maybe move this into main loop (to make isr a tiny bit faster...)?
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

// TODO make sense to be inline? i was just hoping to reduce function call
// overhead, and it's presumed timing impact
// TODO TODO why does this function need global state again? does it?
// I'm pretty sure this function is wraparound-safe.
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

// TODO TODO compare timing accuracy with w/o some interrupt based
// implementation (would timer interrupts really help? when?)
void run_sequence() {
    // TODO probably add other parameters to have this go low periodically too,
    // if allowing recovery from laser power actually has a place...
    if (recording_indicator_pin) {
        digitalWrite(recording_indicator_pin, HIGH);
    }

    // TODO TODO was the casting the serial.prints did with the same rhs values
    // actually necessary (needed here?)?
    unsigned long pre_pulse_us = settings.control.timing.pre_pulse_us;
    unsigned long pulse_us = settings.control.timing.pulse_us;
    unsigned long post_pulse_us = settings.control.timing.post_pulse_us;

    // Optional. Should default to 0 if not specified in Python.
    unsigned long pulse_train_on_us = settings.control.timing.pulse_train_on_us;
    unsigned long pulse_train_off_us = settings.control.timing.pulse_train_off_us;

    bool using_pulse_train = (pulse_train_on_us > 0) && (pulse_train_off_us > 0);

    #ifdef DEBUG_PRINTS
    // TODO just do some tests that are near uint32 max (unsigned long) to check
    // i'm not messing some implicit conversion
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
                busy_wait_us(pulse_train_on_us);
                // TODO modify so that if pulse_us would finish be the time we would
                // switch high again, this is skipped (so that the total trial length is
                // what you'd expect more often)
                digital_write_pin_group_balance_and_timing(&group, LOW);
                busy_wait_us(pulse_train_off_us);
            }
        } else {
            digital_write_pin_group_balance_and_timing(&group, HIGH);
            if (tracing) {
                busy_wait_us_and_trace_pressure(pulse_us, i + 1, 1);
            } else {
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

    // TODO maybe sure this is on a pin that bootloader doesn't send high
    if (recording_indicator_pin) {
        digitalWrite(recording_indicator_pin, LOW);
    }

    finish();
}

// TODO maybe somehow check that this is consistent w/ type of values defined in
// olf.options? (or define it in arduino compilation args, maybe just leaving it
// undefined otherwise, and then parse from *.options in python, the same way
// i'm planning on doing some of the validation)
const uint16_t MAX_NUM_PINS = 256;
// TODO maybe implement this as bitmask instead?
// TODO does it actually matter if we initialize this (currently do in setup)?
bool unique_output_pins[MAX_NUM_PINS];

void setup() {
    // Some other code added a delay after this, but I can't see why that'd be
    // necessary...
    // https://www.codeproject.com/articles/1012319/arduino-software-reset
    wdt_disable();

    // TODO find some way to write all digital pins this has access to low
    // (on the particular hardware uploaded to)
    // hack to fix issue of recording starting immediately (b/c thorsync reads
    // recording_indicator_pin as ~1-2v, and that triggers it). these should be
    // recording_indicator_pin and timing_output_pin, with the settings i'm
    // currently using.
    // TODO 2022-04-04: delete, but test it doesn't break the upstairs setup, where pin
    // 33 is actually recording_indicator_pin. downstairs currently is using 36 for
    // that, which isn't mentioned here, so it would seem to be unnecessary (though
    // maybe it could fix that issue where the recording ~randomly seems to not trigger
    // sometimes? or is that just bad wiring?)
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

    // TODO maybe print some message to identify this device? maybe even available pins
    // (though not sure how to calculate... maybe just hardcode based on a few hardware
    // targets?)?

    // If `i` is of type uint8_t, with MAX_NUM_PINS == 256, this seems to not
    // terminate (presumably because wraparound at the very last i++ (when loop
    // should be broken out of, without any more executions of body).
    // TODO maybe use something like peterpolidoro's array / a similar class of
    // will's here?
    for (uint16_t i=0; i<MAX_NUM_PINS; i++) {
      unique_output_pins[i] = false;
    }

    // TODO does nanopb generate appropriate min message sizes?
    // or some way to do something like that? (don't think so)
    // TODO just parse the varint size first and wait until we have that many
    // bytes available before decoding? (or modify pb_decode_ex / stuff it calls
    // to achieve that?)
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

    if (follow_hardware_timing) {
        pinMode(external_timing_pin, INPUT);

        // TODO does this persist across resets? need to explicitly initialize
        // it detached or something?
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
    // TODO maybe wait until next high transition / python closing serial
    // connection (doesn't seem to be a great way to detect latter, unless
    // sending a heartbeat or something from the host)? or just stay low? (cause
    // pin 13 flashes in boot loader, so it'll flash in the end of the last
    // trial...)
    if (pin_seq_idx == pin_seq.pin_groups_count) {
        // TODO TODO TODO make this delay configurable with a parameter
        // (right now, this is mainly to deal w/ the timing output pin going
        // high (seemingly) after the reset. none of valve pins going high.
        // arduino mega.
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

