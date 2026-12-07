//! Recording attribution, not an authorization boundary. Owner strings come from the webview.
//! Keep a completed result until its original draft acknowledges it, including across reloads.
#[derive(Default)]
pub struct DictationOwner {
    owner: Option<String>,
    phase: &'static str,
    sequence: u64,
    result: Option<Result<String, String>>,
    acknowledged: Option<(String, u64)>,
}
impl DictationOwner {
    pub fn owner(&self) -> Option<String> { self.owner.clone() }
    pub fn phase(&self) -> &'static str { if self.owner.is_none() { "idle" } else { self.phase } }
    pub fn idle(&self) -> Result<(), String> {
        if self.owner.is_some() { Err("Voice input is already in use by its original conversation.".into()) } else { Ok(()) }
    }
    fn check(&self, owner: &str) -> Result<(), String> {
        if owner.is_empty() || self.owner.as_deref() != Some(owner) { Err("This voice input belongs to a different or unknown owner.".into()) } else { Ok(()) }
    }
    pub fn start(&mut self, owner: String) -> Result<(), String> {
        self.idle()?;
        if owner.trim().is_empty() { return Err("Voice input requires an explicit owner.".into()); }
        self.sequence += 1; self.owner = Some(owner); self.phase = "starting"; self.result = None; Ok(())
    }
    pub fn started(&mut self, owner: &str, success: bool) -> Result<(), String> {
        self.check(owner)?;
        if success { self.phase = "recording"; } else { self.owner = None; }
        Ok(())
    }
    pub fn stop(&mut self, owner: &str) -> Result<(), String> {
        self.check(owner)?;
        if self.phase != "recording" { return Err("Voice input is not ready to stop.".into()); }
        self.phase = "transcribing"; Ok(())
    }
    pub fn complete(&mut self, owner: &str, result: Result<String, String>) -> Result<(), String> {
        self.check(owner)?;
        if self.phase != "transcribing" { return Err("Voice input is not transcribing.".into()); }
        self.result = Some(result); self.phase = "ready"; Ok(())
    }
    pub fn result(&self, owner: &str) -> Result<(u64, Result<String, String>), String> {
        self.check(owner)?;
        self.result.clone().map(|result|(self.sequence,result)).ok_or_else(||"Voice input has no completed result.".into())
    }
    pub fn acknowledge(&mut self, owner: &str, id: u64) -> Result<(), String> {
        if self.acknowledged.as_ref() == Some(&(owner.to_owned(), id)) { return Ok(()); }
        self.check(owner)?;
        if self.phase != "ready" || id != self.sequence { return Err("Voice input result changed.".into()); }
        self.acknowledged = Some((owner.to_owned(), id)); self.owner = None; self.result = None; Ok(())
    }
    pub fn finish_direct(&mut self, owner: &str) -> Result<(), String> {
        self.check(owner)?;
        if self.phase != "transcribing" { return Err("Voice input is not transcribing.".into()); }
        self.acknowledged = Some((owner.to_owned(), self.sequence));
        self.owner = None;
        self.result = None;
        Ok(())
    }
    pub fn cancel(&mut self, owner: &str) -> Result<(), String> {
        self.check(owner)?;
        // Neither microphone setup nor Whisper is cancellable in the existing native API.
        if self.phase != "recording" && self.phase != "ready" { return Err("Wait for voice input to finish before cancelling.".into()); }
        self.owner = None; self.result = None; Ok(())
    }
}
#[cfg(test)] mod tests {
    use super::*;
    #[test] fn another_owner_cannot_stop_cancel_or_start() {
        let mut s=DictationOwner::default(); s.start("A".into()).unwrap(); s.started("A",true).unwrap();
        assert!(s.stop("B").is_err()); assert!(s.cancel("B").is_err()); assert!(s.start("B".into()).is_err());
        s.stop("A").unwrap(); assert!(s.start("B".into()).is_err()); assert!(s.cancel("A").is_err()); assert!(s.cancel("B").is_err());
    }
    #[test] fn ready_survives_reload_and_repeated_reads_until_original_ack() {
        let mut s=DictationOwner::default(); s.start("A".into()).unwrap(); s.started("A",true).unwrap(); s.stop("A").unwrap();
        s.complete("A",Ok("draft".into())).unwrap(); assert!(s.result("B").is_err());
        let first=s.result("A").unwrap(); assert_eq!(first,s.result("A").unwrap()); assert!(s.start("B".into()).is_err());
        s.acknowledge("A",first.0).unwrap(); s.acknowledge("A",first.0).unwrap();
        s.start("B".into()).unwrap(); s.acknowledge("A",first.0).unwrap(); assert_eq!(s.owner().as_deref(),Some("B"));
    }
    #[test] fn no_owner_claim_and_failed_setup_do_not_leave_an_orphan_lock() {
        let mut s=DictationOwner::default(); assert!(s.start("".into()).is_err()); assert!(s.cancel("A").is_err());
        s.start("settings:voice-test".into()).unwrap(); s.started("settings:voice-test",false).unwrap(); assert!(s.idle().is_ok());
    }
}
