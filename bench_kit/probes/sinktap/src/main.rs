// SPDX-License-Identifier: GPL-3.0-or-later
//! sinktap - stamps the first audio on the benchmark rig's null sink (M9).
//!
//!   sinktap [--target bench_sink] [--threshold 0.001] [--quiet-ms 200] [--seconds N]
//!
//! It captures the sink's monitor (`stream.capture.sink`), so it hears every contender the same
//! way: whatever plays into the sink. stdout, one line per event, CLOCK_MONOTONIC nanoseconds
//! (Python's `time.monotonic_ns()` reads the same clock):
//!   ready <ns>                    the capture is streaming (start the contender after this)
//!   sound <ns> peak=<p>           the first block above the threshold after silence
//!   silence <ns>                  no block above the threshold for --quiet-ms
//!   format rate=<r> channels=<c>  the negotiated format
//! The stamp is when the block reached this process: a constant graph delay (one quantum) is
//! in every contender's number alike.
use pipewire as pw;
use pw::spa;
use pw::spa::param::format::{MediaSubtype, MediaType};
use pw::spa::param::format_utils;
use pw::spa::pod::Pod;
use std::cell::Cell;
use std::io::Write;
use std::rc::Rc;
use std::time::Duration;

fn now_ns() -> u64 {
    let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
    // SAFETY: clock_gettime only writes the timespec we pass.
    unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) };
    ts.tv_sec as u64 * 1_000_000_000 + ts.tv_nsec as u64
}

fn say(line: String) {
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "{line}");
    let _ = out.flush();
}

struct Opts {
    target: String,
    threshold: f32,
    quiet_ns: u64,
    seconds: Option<u64>,
}

fn opts() -> Opts {
    let mut o = Opts { target: "bench_sink".into(), threshold: 0.001, quiet_ns: 200_000_000, seconds: None };
    let mut a = std::env::args().skip(1);
    while let Some(k) = a.next() {
        let v = a.next().unwrap_or_else(|| usage(&k));
        match k.as_str() {
            "--target" => o.target = v,
            "--threshold" => o.threshold = v.parse().unwrap_or_else(|_| usage(&k)),
            "--quiet-ms" => o.quiet_ns = v.parse::<u64>().unwrap_or_else(|_| usage(&k)) * 1_000_000,
            "--seconds" => o.seconds = Some(v.parse().unwrap_or_else(|_| usage(&k))),
            _ => usage(&k),
        }
    }
    o
}

fn usage(k: &str) -> ! {
    eprintln!("sinktap: bad argument {k}; see the source header for the options");
    std::process::exit(2)
}

#[derive(Default)]
struct State {
    format: spa::param::audio::AudioInfoRaw,
    sounding: bool,
    last_loud: u64,
}

fn main() -> Result<(), pw::Error> {
    let o = opts();
    pw::init();
    let mainloop = pw::main_loop::MainLoopRc::new(None)?;
    let context = pw::context::ContextRc::new(&mainloop, None)?;
    let core = context.connect_rc(None)?;
    let ml = mainloop.clone();
    let _core_listener = core
        .add_listener_local()
        .error(move |id, _seq, _res, msg| {
            eprintln!("sinktap: PipeWire error on {id}: {msg}");
            ml.quit();
        })
        .register();
    let props = pw::properties::properties! {
        "media.type" => "Audio",
        "media.category" => "Capture",
        "media.role" => "Music",
        "node.name" => "bench-sinktap",
        "target.object" => o.target.clone(),
        "stream.capture.sink" => "true",
    };
    let stream = pw::stream::StreamRc::new(core.clone(), "bench-sinktap", props)?;
    let ready = Rc::new(Cell::new(false));
    let ready_l = ready.clone();
    let (threshold, quiet_ns) = (o.threshold, o.quiet_ns);
    let _listener = stream
        .add_local_listener_with_user_data(State::default())
        .state_changed(move |_, _, _, new| {
            if matches!(new, pw::stream::StreamState::Streaming) && !ready_l.get() {
                ready_l.set(true);
                say(format!("ready {}", now_ns()));
            }
            if let pw::stream::StreamState::Error(e) = new {
                eprintln!("sinktap: stream error: {e}");
            }
        })
        .param_changed(|_, st, id, param| {
            let Some(param) = param else { return };
            if id != pw::spa::param::ParamType::Format.as_raw() {
                return;
            }
            let Ok((mt, ms)) = format_utils::parse_format(param) else { return };
            if mt == MediaType::Audio && ms == MediaSubtype::Raw && st.format.parse(param).is_ok() {
                say(format!("format rate={} channels={}", st.format.rate(), st.format.channels()));
            }
        })
        .process(move |stream, st| {
            let Some(mut buffer) = stream.dequeue_buffer() else { return };
            let at = now_ns();
            let datas = buffer.datas_mut();
            let Some(data) = datas.first_mut() else { return };
            let offset = data.chunk().offset() as usize;
            let size = data.chunk().size() as usize;
            let Some(bytes) = data.data() else { return };
            let end = (offset + size).min(bytes.len());
            let mut peak = 0.0f32;
            for s in bytes[offset.min(end)..end].chunks_exact(4) {
                peak = peak.max(f32::from_le_bytes([s[0], s[1], s[2], s[3]]).abs());
            }
            if peak > threshold {
                if !st.sounding {
                    st.sounding = true;
                    say(format!("sound {at} peak={peak:.4}"));
                }
                st.last_loud = at;
            } else if st.sounding && at.saturating_sub(st.last_loud) > quiet_ns {
                st.sounding = false;
                say(format!("silence {at}"));
            }
        })
        .register()?;
    connect(&stream)?;
    let _stop = o.seconds.map(|s| {
        let ml = mainloop.clone();
        let t = mainloop.loop_().add_timer(move |_| ml.quit());
        let _ = t.update_timer(Some(Duration::from_secs(s)), None);
        t
    });
    // A dropped stdout (the reader exited) ends the probe at its next line; so does SIGTERM.
    mainloop.run();
    Ok(())
}

/// F32LE, two channels (PipeWire mixes down), the rate left to the graph.
fn connect(stream: &pw::stream::StreamRc) -> Result<(), pw::Error> {
    let mut info = spa::param::audio::AudioInfoRaw::new();
    info.set_format(spa::param::audio::AudioFormat::F32LE);
    info.set_channels(2);
    let obj = pw::spa::pod::Object {
        type_: pw::spa::utils::SpaTypes::ObjectParamFormat.as_raw(),
        id: pw::spa::param::ParamType::EnumFormat.as_raw(),
        properties: info.into(),
    };
    let values: Vec<u8> = pw::spa::pod::serialize::PodSerializer::serialize(
        std::io::Cursor::new(Vec::new()),
        &pw::spa::pod::Value::Object(obj),
    )
    .expect("serialize the format pod")
    .0
    .into_inner();
    let mut params = [Pod::from_bytes(&values).expect("format pod")];
    stream.connect(
        spa::utils::Direction::Input,
        None,
        pw::stream::StreamFlags::AUTOCONNECT | pw::stream::StreamFlags::MAP_BUFFERS,
        &mut params,
    )
}
