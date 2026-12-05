fn main() {
    // Bake the update channel into the binary so each build self-identifies its
    // update feed (stable by default; `KDNAWORK_UPDATE_CHANNEL=test` builds a
    // test-channel app). The runtime also honors the same env var as an override.
    println!("cargo:rerun-if-env-changed=KDNAWORK_UPDATE_CHANNEL");
    let channel = std::env::var("KDNAWORK_UPDATE_CHANNEL").unwrap_or_else(|_| "stable".into());
    println!("cargo:rustc-env=KDNAWORK_UPDATE_CHANNEL={channel}");
    tauri_build::build()
}
