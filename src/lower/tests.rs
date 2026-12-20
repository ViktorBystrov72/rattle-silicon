use super::lower;

fn reject(src: &str) {
    assert!(!lower(src).expect_err(src).is_empty());
}

#[test]
fn entry_and_forward_calls() {
    for n in [0, 42, 255] {
        let ir = lower(&format!(
            "#![dialect(Rust)] fn main() -> u8 {{ next({n}) }} pub fn next(x: u8) -> u8 {{ x }}"
        ))
        .unwrap();
        assert!(ir.contains(&format!("call i8 @f1(i8 {n})")));
        assert!(ir.contains("zext i8"));
    }
    assert!(lower("fn main() {}").unwrap().contains("ret i32 0"));
}

#[test]
fn pairs_unsigned_comparisons_and_variadic_calls() {
    let ir = lower(
        r#"
        fn choose(x: u64, limit: u64, flag: bool) -> (&'static str, bool) {
            let label = if x < limit { "a" } else if x >= 90 { "b" } else { "c" };
            (label, !flag && x != 0 || x == limit)
        }
        fn main() {
            let p = choose(18446744073709551615u64, 50, false);
            println!("{} {}", p.0, p.1);
        }
    "#,
    )
    .unwrap();
    for inst in [
        "icmp ult i64",
        "icmp uge i64",
        "18446744073709551615",
        "phi ptr",
        "phi i1",
        "select i1",
        "call i32 (ptr, ...) @printf(ptr @pair, ptr",
    ] {
        assert!(ir.contains(inst), "{inst}");
    }
}

#[test]
fn literal_bytes_cannot_become_ir_or_format_directives() {
    let ir = lower(r#"fn main() { println!("%n\"\\\n{{}}é"); }"#).unwrap();
    assert!(ir.contains(r#"c"\25\6E\22\5C\0A\7B\7D\C3\A9\00""#));
    assert!(!ir.contains("%n"));
    assert!(ir.contains("call i32 (ptr, ...) @printf(ptr @line, ptr @s0)"));
    reject(r#"fn main() { println!("x\0y"); }"#);
}

#[test]
fn logical_rhs_is_emitted_only_in_its_arm() {
    for (expr, arm) in [("false && noisy()", 0), ("true || noisy()", 1)] {
        let ir = lower(&format!(
            r#"
            fn main() {{ let value = {expr}; }}
            fn noisy() -> bool {{ println!("rhs"); true }}
        "#
        ))
        .unwrap();
        let branch = ir.lines().find(|s| s.contains("br i1")).unwrap();
        let label = branch
            .split("label %")
            .nth(arm + 1)
            .unwrap()
            .trim_end_matches(", ");
        assert!(ir.contains(&format!("{label}:\n  %")));
        let call = ir.split_once("call i1 @f1()").unwrap().0;
        assert!(call.lines().rev().nth(1).unwrap().starts_with(label));
    }
}

#[test]
fn checked_addition_and_nested_loop_locals() {
    let ir = lower(
        "fn main() {
        let mut i: u8 = 253;
        while i < 255u8 {
            let mut j = 0u64;
            while j < 2 { j = j + 1; }
            i = i + 1u8;
        }
    }",
    )
    .unwrap();
    for ty in ["i8", "i64"] {
        assert!(ir.contains(&format!(
            "call {{ {ty}, i1 }} @llvm.uadd.with.overflow.{ty}"
        )));
    }
    assert_eq!(
        ir.matches("call void @llvm.trap()\n  unreachable").count(),
        2
    );
    assert!(!ir.split_once("br label").unwrap().1.contains("alloca"));
}

#[test]
fn rejects_unproved_loops_and_counter_substitution() {
    for body in [
        "while true {}",
        "while i <= 3 { i = i + 1; }",
        "while i < 3u8 { i = i + 1; }",
        "while i < n { i = i + 1; }",
        "while i < 3 { i = i + 2; }",
        "while i < 3 { i = n + 1; }",
        "while i < 3 { i = i + 1; n = 0; }",
        "while i < 3 { if true { i = i + 1; } }",
        "while i < 3 { let mut i = 0u64; i = i + 1; }",
        "while i < 3 { if false { i = 0; } i = i + 1; }",
        "while i < 3 { n = { i = 0; 1 }; i = i + 1; }",
        "while i < 3 { let mut j = 0u64; while j < 1 { i = 0; j = j + 1; } i = i + 1; }",
        "while i < 3 { let mut r#i = 0u64; i = i + 1; }",
        "while i < 3 { r#i = 0; i = i + 1; }",
        "i = 0; while i < 3 { i = i + 1; }",
        "let mut j = n; while j < 3 { j = j + 1; }",
    ] {
        reject(&format!(
            "fn main() {{ let mut i = 0u64; let mut n = 2u64; {body} }}"
        ));
    }
}

#[test]
fn unsupported_inputs_fail_closed() {
    for src in [
        "",
        "fn main(",
        "fn main(x: bool) {}",
        "fn main() -> u64 { 0 }",
        "fn main() {} fn main() {}",
        "fn main() -> u8 { true }",
        "fn main() -> u8 { 256 }",
        "fn main() { let x = 18446744073709551616u64; }",
        "fn main() { let x = 3i32; }",
        "fn main() { let x: u8 = 0u64; }",
        "fn main() { let x = true; x = false; }",
        "fn main() { missing(); }",
        "fn f(x: u8) {} fn main() { f(); }",
        "fn f() {} fn main() { let f = true; f(); }",
        "fn main() { let x = if true { 1u8 } else { false }; }",
        "fn main() { if true { let x = 0; } let y = x; }",
        "fn main() { let x = false && unknown(); }",
        "fn main() { let x = 1u8 + 2u64; }",
        "fn main() { let x = 1u8 * 2; }",
        "fn main() { #[cfg(any())] println!(\"text\"); }",
        "fn main() { panic!(); }",
        r#"fn main() { println!("hello"invalid); }"#,
        r#"fn main() { let label = "data"invalid; }"#,
        r#"fn main() { println!("{} {}", "data"invalid, false); }"#,
        "fn main() { println!(\"{}\", true); }",
        "fn main() { println!(\"{} {}\", true, false); }",
        "fn main() { let p = (\"ok\",true); let n = p.2; }",
        "fn main() { let p = (true, false); }",
    ] {
        reject(src);
    }
}
