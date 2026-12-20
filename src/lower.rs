//! Lower the checked Rust dialect subset to LLVM IR for Apple arm64.
//!
//! The caller must pass the same source it checked with AnTT. This pass
//! independently checks the operations it emits. It is not a Rust frontend.
//! Only compiler-generated names and escaped bytes enter the output module.

//! Functions take scalar or pair arguments and return a value via the tail
//! expression. Unsuffixed integers use their immediate numeric context or
//! default to u64. Local shadowing and writes to active counters are rejected.
//! Strings are static, NUL-free UTF-8. The two print forms are a literal
//! line and a "{} {}" format with a string and a boolean.

mod expr;
mod loops;
#[cfg(test)]
mod tests;

use std::collections::HashMap;
use syn::ext::IdentExt;
use syn::{Block, Expr, FnArg, Item, ItemFn, Pat, ReturnType, Stmt, Type};

type Result<T> = std::result::Result<T, String>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Ty {
    Unit,
    U8,
    U64,
    Bool,
    Str,
    Pair,
}

impl Ty {
    fn ir(self) -> &'static str {
        match self {
            Self::Unit => "void",
            Self::U8 => "i8",
            Self::U64 => "i64",
            Self::Bool => "i1",
            Self::Str => "ptr",
            Self::Pair => "{ ptr, i1 }",
        }
    }

    fn parse(ty: &Type) -> Result<Self> {
        match ty {
            Type::Path(p) if p.qself.is_none() && p.path.is_ident("u8") => Ok(Self::U8),
            Type::Path(p) if p.qself.is_none() && p.path.is_ident("u64") => Ok(Self::U64),
            Type::Path(p) if p.qself.is_none() && p.path.is_ident("bool") => Ok(Self::Bool),
            Type::Reference(r)
                if r.mutability.is_none()
                    && r.lifetime.as_ref().is_some_and(|l| l.ident == "static")
                    && matches!(&*r.elem, Type::Path(p) if p.qself.is_none() && p.path.is_ident("str")) =>
            {
                Ok(Self::Str)
            }
            Type::Tuple(t) if t.elems.is_empty() => Ok(Self::Unit),
            Type::Tuple(t)
                if t.elems.len() == 2
                    && Self::parse(&t.elems[0])? == Self::Str
                    && Self::parse(&t.elems[1])? == Self::Bool =>
            {
                Ok(Self::Pair)
            }
            Type::Paren(p) => Self::parse(&p.elem),
            _ => Err("unsupported type".into()),
        }
    }

    fn integer(self) -> bool {
        matches!(self, Self::U8 | Self::U64)
    }
}

struct Value(Ty, String);

impl Value {
    fn unit() -> Self {
        Self(Ty::Unit, String::new())
    }

    fn check(self, expected: Option<Ty>) -> Result<Self> {
        if let Some(ty) = expected
            && self.0 != ty
        {
            return Err(format!("expected {ty:?}, found {:?}", self.0));
        }
        Ok(self)
    }
}

fn plain(attrs: &[syn::Attribute]) -> Result<()> {
    if attrs.is_empty() {
        Ok(())
    } else {
        Err("unsupported attribute".into())
    }
}

fn binding(pat: &Pat) -> Result<(String, bool)> {
    if let Pat::Ident(p) = pat {
        plain(&p.attrs)?;
        if p.by_ref.is_none() && p.subpat.is_none() {
            return Ok((p.ident.unraw().to_string(), p.mutability.is_some()));
        }
    }
    Err("expected a simple binding".into())
}

struct Signature {
    id: usize,
    params: Vec<(String, bool, Ty)>,
    ret: Ty,
}

impl Signature {
    fn parse(id: usize, f: &ItemFn) -> Result<Self> {
        plain(&f.attrs)?;
        let s = &f.sig;
        if s.constness.is_some()
            || s.asyncness.is_some()
            || s.unsafety.is_some()
            || s.abi.is_some()
            || s.variadic.is_some()
            || s.generics.lt_token.is_some()
            || s.generics.where_clause.is_some()
            || matches!(f.vis, syn::Visibility::Restricted(_))
        {
            return Err(format!("unsupported signature for {}", s.ident));
        }
        let mut params = Vec::new();
        for arg in &s.inputs {
            let FnArg::Typed(param) = arg else {
                return Err("unsupported receiver".into());
            };
            plain(&param.attrs)?;
            let (name, mutable) = binding(&param.pat)?;
            let ty = Ty::parse(&param.ty)?;
            if ty == Ty::Unit {
                return Err("unsupported unit parameter".into());
            }
            params.push((name, mutable, ty));
        }
        let ret = match &s.output {
            ReturnType::Default => Ty::Unit,
            ReturnType::Type(_, ty) => Ty::parse(ty)?,
        };
        Ok(Self { id, params, ret })
    }
}

const PRELUDE: &str = r#"target triple = "arm64-apple-macosx11.0.0"
declare i32 @printf(ptr, ...)
declare { i8, i1 } @llvm.uadd.with.overflow.i8(i8, i8)
declare { i64, i1 } @llvm.uadd.with.overflow.i64(i64, i64)
declare void @llvm.trap()
@line = private constant [4 x i8] c"%s\0A\00"
@pair = private constant [7 x i8] c"%s %s\0A\00"
@yes = private constant [5 x i8] c"true\00"
@no = private constant [6 x i8] c"false\00"
"#;

/// Emit a complete module or return a diagnostic without partial output.
pub fn lower(source: &str) -> std::result::Result<String, String> {
    let file = syn::parse_file(source).map_err(|e| format!("invalid source: {e}"))?;
    if file.shebang.is_some()
        || !match file.attrs.as_slice() {
            [] => true,
            [a] => {
                a.path().is_ident("dialect")
                    && a.parse_args::<syn::Ident>().is_ok_and(|i| i == "Rust")
            }
            _ => false,
        }
    {
        return Err("unsupported file header".into());
    }
    let mut functions = Vec::new();
    let mut signatures = HashMap::new();
    for (id, item) in file.items.iter().enumerate() {
        let Item::Fn(f) = item else {
            return Err("only function items are supported".into());
        };
        let name = f.sig.ident.unraw().to_string();
        if signatures
            .insert(name.clone(), Signature::parse(id, f)?)
            .is_some()
        {
            return Err(format!("duplicate function {name}"));
        }
        functions.push((name, f));
    }
    let main = signatures.get("main").ok_or("missing main")?;
    if !main.params.is_empty() || !matches!(main.ret, Ty::Unit | Ty::U8) {
        return Err("main must take no arguments and return u8 or ()".into());
    }
    let mut module = PRELUDE.to_owned();
    let mut strings = HashMap::new();
    for (name, f) in functions {
        let mut emitter = Function {
            signatures: &signatures,
            strings: &mut strings,
            module: &mut module,
            locals: Vec::new(),
            counters: Vec::new(),
            allocations: String::new(),
            code: String::new(),
            current: "entry".into(),
            next: 0,
        };
        emitter
            .emit_function(&signatures[&name], &f.block)
            .map_err(|e| format!("in {name}: {e}"))?;
    }
    module.push_str("define i32 @main() {\n");
    if main.ret == Ty::U8 {
        module.push_str(&format!(
            "  %status = call i8 @f{}()\n  %exit = zext i8 %status to i32\n  ret i32 %exit\n",
            main.id
        ));
    } else {
        module.push_str(&format!("  call void @f{}()\n  ret i32 0\n", main.id));
    }
    module.push_str("}\n");
    Ok(module)
}

struct Local {
    name: String,
    mutable: bool,
    ty: Ty,
    slot: String,
    constant_init: bool,
    depth: usize,
}

struct Function<'a> {
    signatures: &'a HashMap<String, Signature>,
    strings: &'a mut HashMap<String, String>,
    module: &'a mut String,
    locals: Vec<Local>,
    counters: Vec<usize>,
    allocations: String,
    code: String,
    current: String,
    next: usize,
}

impl Function<'_> {
    fn fresh(&mut self) -> String {
        self.next += 1;
        format!("v{}", self.next)
    }

    fn emit(&mut self, inst: &str) {
        self.code.push_str(&format!("  {inst}\n"));
    }

    fn reg(&mut self, inst: &str) -> String {
        let reg = format!("%{}", self.fresh());
        self.emit(&format!("{reg} = {inst}"));
        reg
    }

    fn label(&mut self, name: String) {
        self.code.push_str(&format!("{name}:\n"));
        self.current = name;
    }

    fn emit_function(&mut self, sig: &Signature, body: &Block) -> Result<()> {
        let mut args = Vec::new();
        for (i, (name, mutable, ty)) in sig.params.iter().enumerate() {
            args.push(format!("{} %p{i}", ty.ir()));
            self.bind(name.clone(), *mutable, Value(*ty, format!("%p{i}")), false)?;
        }
        let result = self.block(body, Some(sig.ret))?;
        if sig.ret == Ty::Unit {
            self.emit("ret void");
        } else {
            self.emit(&format!("ret {} {}", sig.ret.ir(), result.1));
        }
        self.module.push_str(&format!(
            "define internal {} @f{}({}) {{\nentry:\n{}{}}}\n",
            sig.ret.ir(),
            sig.id,
            args.join(", "),
            self.allocations,
            self.code
        ));
        Ok(())
    }

    fn lookup(&self, name: &str) -> Result<usize> {
        self.locals
            .iter()
            .position(|l| l.name == name)
            .ok_or_else(|| format!("unknown local {name}"))
    }

    fn bind(
        &mut self,
        name: String,
        mutable: bool,
        value: Value,
        constant_init: bool,
    ) -> Result<()> {
        if self.lookup(&name).is_ok() {
            return Err(format!("shadowed or duplicate binding {name}"));
        }
        if value.0 == Ty::Unit {
            return Err("unsupported unit binding".into());
        }
        let ty = value.0.ir();
        // Allocate once, even for declarations inside a loop.
        let slot = format!("%{}", self.fresh());
        self.allocations
            .push_str(&format!("  {slot} = alloca {ty}\n"));
        self.emit(&format!("store {ty} {}, ptr {slot}", value.1));
        self.locals.push(Local {
            name,
            mutable,
            ty: value.0,
            slot,
            constant_init,
            depth: self.counters.len(),
        });
        Ok(())
    }

    fn statement(&mut self, stmt: &Stmt) -> Result<()> {
        match stmt {
            Stmt::Local(l) => {
                plain(&l.attrs)?;
                let init = l.init.as_ref().ok_or("missing initializer")?;
                if init.diverge.is_some() {
                    return Err("unsupported let-else".into());
                }
                let (pat, expected) = match &l.pat {
                    Pat::Type(t) => {
                        plain(&t.attrs)?;
                        (&*t.pat, Some(Ty::parse(&t.ty)?))
                    }
                    p => (p, None),
                };
                let (name, mutable) = binding(pat)?;
                let value = self.expr(&init.expr, expected)?;
                self.bind(name, mutable, value, loops::integer(&init.expr).is_some())
            }
            Stmt::Expr(e, semi) => {
                self.expr(e, semi.is_none().then_some(Ty::Unit))?;
                Ok(())
            }
            Stmt::Macro(m) => {
                plain(&m.attrs)?;
                self.print(&m.mac)
            }
            Stmt::Item(_) => Err("unsupported nested item".into()),
        }
    }

    fn block(&mut self, block: &Block, expected: Option<Ty>) -> Result<Value> {
        let mark = self.locals.len();
        let mut value = Value::unit();
        for (i, stmt) in block.stmts.iter().enumerate() {
            if let Stmt::Expr(e, None) = stmt
                && i + 1 == block.stmts.len()
            {
                value = self.expr(e, expected)?;
                break;
            }

            self.statement(stmt)?;
        }
        self.locals.truncate(mark);
        value.check(expected)
    }
}
