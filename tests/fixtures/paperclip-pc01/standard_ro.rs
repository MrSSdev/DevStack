use paperclip_runner_core::codex_provider::{
    CodexProvider, CodexProviderConfig, CodexProviderEvent,
};
use std::fs;
use std::io::ErrorKind;
use std::os::unix::fs::DirBuilderExt;
use std::path::PathBuf;
use std::thread;
use std::time::{Duration, Instant};
use uuid::Uuid;

struct Workspace(PathBuf);

impl Drop for Workspace {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn standard_turn_reads_from_stock_ro_executor_and_drains() {
    let repo =
        PathBuf::from(std::env::var_os("DEVSTACK_TEST_SOURCE").expect("DevStack fixture root"));
    let nonce = Uuid::new_v4();
    let workspace = std::env::temp_dir().join(format!("pc01-standard-ro-{nonce}"));
    fs::DirBuilder::new()
        .mode(0o700)
        .create(&workspace)
        .unwrap();
    let workspace = Workspace(workspace);
    let marker = format!("fixture-marker-{nonce}\n");
    fs::write(workspace.0.join("marker.txt"), &marker).unwrap();
    let cwd = workspace.0.to_str().unwrap();
    let app = repo.join("tests/fixtures/paperclip-pc01/standard-ro-app.py");
    let config = CodexProviderConfig {
        provider: "codex".to_owned(),
        driver: "codex_app_server".to_owned(),
        provider_version: "fixture".to_owned(),
        command: "/usr/bin/python3".into(),
        args: vec![
            "-I".to_owned(),
            "-S".to_owned(),
            "-B".to_owned(),
            app.to_str().unwrap().to_owned(),
            repo.to_str().unwrap().to_owned(),
            cwd.to_owned(),
        ],
        cwd: cwd.to_owned(),
        model: Some("test-model".to_owned()),
        provider_session_id: None,
        instructions: String::new(),
        approval_policy: "never".to_owned(),
        externally_sandboxed: true,
        read_only: false, // Core requests Standard. The isolated executor sets the RO ceiling.
        include_skill_instructions: None,
        conversation_mode: None,
    };

    let mut provider = CodexProvider::start(&config, None).expect("start deterministic App Server");
    let pid = provider.process_id();
    let thread_id = provider.thread_id().to_owned();
    let started = provider
        .start_turn("Read the fixture marker.", cwd)
        .expect("start Standard turn");
    let turn_id = started["turn"]["id"].as_str().expect("accepted turn ID");
    let deadline = Instant::now() + Duration::from_secs(30);
    let mut observed = false;
    let mut completed = false;
    loop {
        assert!(
            Instant::now() < deadline,
            "Standard turn or drain timed out"
        );
        match provider.poll().expect("read App Server result and exit") {
            Some(CodexProviderEvent::Notification { method, params })
                if method == "item/completed" =>
            {
                assert!(!observed && !completed);
                assert_eq!(params["threadId"], thread_id);
                assert_eq!(params["turnId"], turn_id);
                assert_eq!(params["item"]["type"], "agentMessage");
                assert_eq!(params["item"]["text"], marker);
                observed = true;
            }
            Some(CodexProviderEvent::Notification { method, params })
                if method == "turn/completed" =>
            {
                assert!(observed && !completed);
                assert_eq!(params["threadId"], thread_id);
                assert_eq!(params["turn"]["id"], turn_id);
                assert_eq!(params["turn"]["status"], "completed");
                completed = true;
            }
            Some(CodexProviderEvent::Notification { method, .. }) if method == "turn/started" => {}
            Some(CodexProviderEvent::Exited {
                exit_code,
                success,
                completed_turn_authoritative,
                ..
            }) => {
                assert!(completed && success && completed_turn_authoritative);
                assert_eq!(exit_code, Some(0));
                break;
            }
            Some(other) => panic!("unexpected event during Standard turn: {other:?}"),
            None => thread::sleep(Duration::from_millis(5)),
        }
    }
    provider
        .shutdown()
        .expect("confirm App Server lineage stopped");
    assert_eq!(
        fs::symlink_metadata(format!("/proc/{pid}"))
            .unwrap_err()
            .kind(),
        ErrorKind::NotFound
    );
    assert_eq!(
        fs::read_to_string(workspace.0.join("marker.txt")).unwrap(),
        marker
    );
    assert_eq!(
        fs::symlink_metadata(workspace.0.join("never-created.txt"))
            .unwrap_err()
            .kind(),
        ErrorKind::NotFound
    );
    fs::remove_dir_all(&workspace.0).expect("remove isolated fixture workspace");
}
