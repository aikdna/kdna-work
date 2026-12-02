//! State boundary for the Mac account and native-process rehearsal bundle.

use std::ffi::OsStr;
use std::fs;
use std::io::ErrorKind;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

pub(super) const IDENTIFIER: &str = "com.aikdna.kdna-work.rehearsal";

type Checked<T> = Result<T, &'static str>;

#[derive(Debug)]
pub(super) struct Scope {
    pub state: PathBuf,
    pub library: PathBuf,
}

impl Scope {
    pub(super) fn validate(
        state: Option<&OsStr>,
        library: Option<&OsStr>,
        homes: &[PathBuf],
        uid: u32,
    ) -> Checked<Self> {
        let state = state.ok_or("set COWORKER_STATE_DIR to an existing private case directory")?;
        let state = private_directory(Path::new(state), uid)?;
        let library = match library {
            Some(path) => private_directory(Path::new(path), uid)?,
            None => state.join("library"),
        };

        if contains(&library, &state)? {
            return Err("the library must have its own directory in the rehearsal case");
        }
        if !contains(&state, &library)? {
            let case = state
                .parent()
                .ok_or("the rehearsal case has no parent directory")?;
            if !contains(case, &library)? || private_directory(case, uid).is_err() {
                return Err("the library must stay in the same private rehearsal case");
            }
        }

        for home in homes {
            for standard in [".kdnawork", ".config/coworker", "kdna-library"] {
                let standard = home.join(standard);
                for path in [&state, &library] {
                    if contains(&standard, path)? || contains(path, &standard)? {
                        return Err("rehearsal cannot use the default Work data or library");
                    }
                }
            }
        }

        // A fresh case can be empty. Check existing entries read or opened at startup,
        // including the SQLite files, vault and log rotation targets.
        for directory in [&state, &state.join("logs"), &state.join("usage"), &library] {
            reject_linked_entries(directory)?;
        }
        Ok(Self { state, library })
    }
}

fn private_directory(path: &Path, uid: u32) -> Checked<PathBuf> {
    if !path.is_absolute() {
        return Err("the rehearsal directory must be an absolute path");
    }
    let path = fs::canonicalize(path).map_err(|_| "the rehearsal directory must exist")?;
    let info = fs::metadata(&path).map_err(|_| "could not inspect the rehearsal directory")?;
    if !info.is_dir() || info.uid() != uid || info.mode() & 0o077 != 0 {
        return Err("the rehearsal directory must be private and owned by the current user");
    }
    Ok(path)
}

fn contains(root: &Path, path: &Path) -> Checked<bool> {
    if path.starts_with(root) {
        return Ok(true);
    }

    // realpath can preserve the typed casing on a case-insensitive macOS volume.
    // Compare the real directory identities too, including a symlinked default.
    let root = match fs::metadata(root) {
        Ok(info) => info,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(false),
        Err(_) => return Err("could not inspect an account data boundary"),
    };
    for parent in path.ancestors() {
        match fs::metadata(parent) {
            Ok(info) if info.dev() == root.dev() && info.ino() == root.ino() => return Ok(true),
            Ok(_) => {}
            Err(error) if error.kind() == ErrorKind::NotFound => {}
            Err(_) => return Err("could not inspect an account data boundary"),
        }
    }
    Ok(false)
}

fn reject_linked_entries(directory: &Path) -> Checked<()> {
    let entries = match fs::read_dir(directory) {
        Ok(entries) => entries,
        Err(error) if error.kind() == ErrorKind::NotFound => return Ok(()),
        Err(_) => return Err("could not inspect the rehearsal data"),
    };
    for entry in entries {
        let entry = entry.map_err(|_| "could not inspect a rehearsal data entry")?;
        let info = entry
            .metadata()
            .map_err(|_| "could not inspect a rehearsal data entry")?;
        if info.is_symlink() || (info.is_file() && info.nlink() > 1) {
            return Err("rehearsal data cannot include linked files or directories");
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{symlink, DirBuilderExt};
    use std::time::{SystemTime, UNIX_EPOCH};

    struct Fixture(PathBuf);

    impl Fixture {
        fn new() -> Self {
            let nonce = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let path = std::env::temp_dir()
                .join(format!("rehearsal-scope-{}-{nonce}", std::process::id()));
            fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
            Self(path)
        }

        fn directory(&self, name: &str) -> PathBuf {
            let path = self.0.join(name);
            fs::DirBuilder::new()
                .recursive(true)
                .mode(0o700)
                .create(&path)
                .unwrap();
            path
        }

        fn validate(
            &self,
            state: Option<&Path>,
            library: Option<&Path>,
            homes: &[PathBuf],
        ) -> Checked<Scope> {
            Scope::validate(
                state.map(Path::as_os_str),
                library.map(Path::as_os_str),
                homes,
                fs::metadata(&self.0).unwrap().uid(),
            )
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).unwrap();
        }
    }

    #[test]
    fn absent_relative_and_missing_state_do_not_create_anything() {
        let fixture = Fixture::new();
        let home = fixture.directory("simulated-home");
        for state in [
            None,
            Some(Path::new("")),
            Some(Path::new("case")),
            Some(fixture.0.join("missing").as_path()),
        ] {
            assert!(fixture
                .validate(state, None, std::slice::from_ref(&home))
                .is_err());
        }
        assert_eq!(fs::read_dir(&home).unwrap().count(), 0);
        assert!(!fixture.0.join("missing").exists());
    }

    #[test]
    fn rejects_either_home_defaults_ancestors_descendants_and_aliases() {
        let fixture = Fixture::new();
        let actual_home = fixture.directory("actual-home");
        let supplied_home = fixture.directory("supplied-home");
        let actual = fixture.directory("actual-home/.kdnawork/state");
        let supplied = fixture.directory("supplied-home/.config/coworker");
        let nested = fixture.directory("actual-home/.kdnawork/state/inside");
        let alias = fixture.0.join("aliased-state");
        symlink(&actual, &alias).unwrap();
        let casing = actual_home.join(".KDNAWORK/STATE");
        if casing.is_dir() {
            assert_eq!(
                fs::metadata(&casing).unwrap().ino(),
                fs::metadata(&actual).unwrap().ino()
            );
            assert!(fixture
                .validate(Some(&casing), None, std::slice::from_ref(&actual_home))
                .is_err());
        }
        for path in [actual, actual_home.clone(), supplied, nested, alias] {
            assert!(fixture
                .validate(
                    Some(&path),
                    None,
                    &[actual_home.clone(), supplied_home.clone()]
                )
                .is_err());
        }
    }

    #[test]
    fn refuses_nonprivate_and_wrong_owner() {
        let fixture = Fixture::new();
        let public = fixture.directory("shared");
        fs::set_permissions(&public, std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
        assert!(fixture.validate(Some(&public), None, &[]).is_err());
        let private = fixture.directory("private");
        let wrong_uid = fs::metadata(&private).unwrap().uid().wrapping_add(1);
        assert!(Scope::validate(Some(private.as_os_str()), None, &[], wrong_uid).is_err());
    }

    #[test]
    fn unowned_library_routes_and_links_cannot_reach_existing_data() {
        let fixture = Fixture::new();
        let home = fixture.directory("simulated-home");
        let actual_library = fixture.directory("simulated-home/kdna-library");
        let state = fixture.directory("private-case/state");
        let elsewhere = fixture.directory("another-case/library");
        for library in [&actual_library, &elsewhere, &state] {
            assert!(fixture
                .validate(Some(&state), Some(library), std::slice::from_ref(&home))
                .is_err());
        }
        symlink(&actual_library, state.join("library")).unwrap();
        assert!(fixture
            .validate(Some(&state), None, std::slice::from_ref(&home))
            .is_err());
    }

    #[test]
    fn refuses_existing_log_and_db_links_without_changing_the_target() {
        let fixture = Fixture::new();
        let home = fixture.directory("simulated-home");
        let old = fixture.directory("simulated-home/.kdnawork/state");
        let old_db = old.join("coworker.db");
        fs::write(&old_db, b"synthetic database").unwrap();
        let state = fixture.directory("private-case/state");
        fs::hard_link(&old_db, state.join("coworker.db")).unwrap();
        assert!(fixture
            .validate(Some(&state), None, std::slice::from_ref(&home))
            .is_err());
        fs::remove_file(state.join("coworker.db")).unwrap();
        let log_dir = fixture.directory("private-case/state/logs");
        symlink(&old_db, log_dir.join("kdna-work-server.log")).unwrap();
        assert!(fixture
            .validate(Some(&state), None, std::slice::from_ref(&home))
            .is_err());
        assert_eq!(fs::read(&old_db).unwrap(), b"synthetic database");
    }

    #[test]
    fn accepts_the_existing_private_layout_and_an_empty_case() {
        let fixture = Fixture::new();
        let home = fixture.directory("simulated-home");
        let state = fixture.directory("private-case/state");
        let library = fixture.directory("private-case/library");
        let logs = fixture.directory("private-case/state/logs");
        fs::write(logs.join("kdna-work-server.log"), b"existing fixture").unwrap();
        let homes = [home];
        let scope = fixture
            .validate(Some(&state), Some(&library), &homes)
            .unwrap();
        assert_eq!(scope.state, fs::canonicalize(&state).unwrap());
        assert_eq!(scope.library, fs::canonicalize(&library).unwrap());

        let scope = fixture.validate(Some(&state), None, &homes).unwrap();
        assert_eq!(scope.library, scope.state.join("library"));
        assert!(!scope.library.exists());
    }
}
