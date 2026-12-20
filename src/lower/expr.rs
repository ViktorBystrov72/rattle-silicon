use super::*;
use syn::{BinOp, ExprBinary, Lit, Member, Token, UnOp, punctuated::Punctuated};

fn string_literal(lit: &syn::LitStr) -> Result<String> {
    if !lit.suffix().is_empty() {
        return Err("unsupported string suffix".into());
    }
    Ok(lit.value())
}

pub(super) fn name(e: &Expr) -> Result<String> {
    if let Expr::Path(p) = e {
        plain(&p.attrs)?;
        if p.qself.is_none()
            && let Some(id) = p.path.get_ident()
        {
            return Ok(id.unraw().to_string());
        }
    }
    Err("expected an unqualified name".into())
}

impl Function<'_> {
    fn string(&mut self, text: String) -> Result<Value> {
        if text.contains('\0') {
            return Err("embedded NUL in string".into());
        }
        // Intern literals so that pointer equality implements string equality.
        let id = self.strings.len();
        let symbol = self.strings.entry(text).or_insert_with_key(|s| {
            let symbol = format!("@s{id}");
            let bytes: String = s.bytes().map(|b| format!("\\{b:02X}")).collect();
            self.module.push_str(&format!(
                "{symbol} = private constant [{} x i8] c\"{bytes}\\00\"\n",
                s.len() + 1
            ));
            symbol
        });
        Ok(Value(Ty::Str, symbol.clone()))
    }

    fn literal(&mut self, lit: &Lit, expected: Option<Ty>) -> Result<Value> {
        match lit {
            Lit::Bool(b) => Ok(Value(Ty::Bool, b.value.to_string())),
            Lit::Str(s) => self.string(string_literal(s)?),
            Lit::Int(n) => {
                let ty = match n.suffix() {
                    "u8" => Ty::U8,
                    "u64" => Ty::U64,
                    "" => expected.filter(|ty| ty.integer()).unwrap_or(Ty::U64),
                    _ => return Err("expected u8 or u64 literal".into()),
                };
                let number = n
                    .base10_parse::<u64>()
                    .map_err(|_| "integer literal exceeds u64")?;
                if ty == Ty::U8 && number > u8::MAX.into() {
                    return Err("integer literal exceeds u8".into());
                }
                Ok(Value(ty, number.to_string()))
            }
            _ => Err("unsupported literal".into()),
        }
    }

    pub(super) fn print(&mut self, mac: &syn::Macro) -> Result<()> {
        if !mac.path.is_ident("println") {
            return Err("only println! is supported".into());
        }
        let args = mac
            .parse_body_with(Punctuated::<Expr, Token![,]>::parse_terminated)
            .map_err(|e| format!("invalid println!: {e}"))?;
        let Some(Expr::Lit(first)) = args.first() else {
            return Err("expected println! format literal".into());
        };
        plain(&first.attrs)?;
        let Lit::Str(fmt) = &first.lit else {
            return Err("expected println! string literal".into());
        };
        let fmt = string_literal(fmt)?;
        // Darwin passes variadic arguments on the stack. Keep the variadic
        // function type explicit at every call site and use fixed formats.
        let args = match args.len() {
            1 => {
                let mut text = String::new();
                let mut chars = fmt.chars();
                while let Some(ch) = chars.next() {
                    if matches!(ch, '{' | '}') && chars.next() != Some(ch) {
                        return Err("unsupported println! format".into());
                    }
                    text.push(ch);
                }
                format!("@line, ptr {}", self.string(text)?.1)
            }
            3 if fmt == "{} {}" => {
                let text = self.expr(&args[1], Some(Ty::Str))?;
                let flag = self.expr(&args[2], Some(Ty::Bool))?;
                let word = self.reg(&format!("select i1 {}, ptr @yes, ptr @no", flag.1));
                format!("@pair, ptr {}, ptr {word}", text.1)
            }
            _ => return Err("unsupported println! format or arguments".into()),
        };
        self.emit(&format!("call i32 (ptr, ...) @printf(ptr {args})"));
        Ok(())
    }

    pub(super) fn expr(&mut self, e: &Expr, expected: Option<Ty>) -> Result<Value> {
        let value = match e {
            Expr::Lit(l) => {
                plain(&l.attrs)?;
                self.literal(&l.lit, expected)?
            }
            Expr::Paren(p) => {
                plain(&p.attrs)?;
                self.expr(&p.expr, expected)?
            }
            Expr::Path(_) => {
                let local = &self.locals[self.lookup(&name(e)?)?];
                Value(
                    local.ty,
                    self.reg(&format!("load {}, ptr {}", local.ty.ir(), local.slot)),
                )
            }
            Expr::Block(b) if b.label.is_none() => {
                plain(&b.attrs)?;
                self.block(&b.block, expected)?
            }
            Expr::Call(c) => {
                plain(&c.attrs)?;
                let id = name(&c.func)?;
                if self.lookup(&id).is_ok() {
                    return Err(format!("cannot call local {id}"));
                }
                let sig = self
                    .signatures
                    .get(&id)
                    .ok_or_else(|| format!("unknown function {id}"))?;
                if c.args.len() != sig.params.len() {
                    return Err(format!(
                        "{id} expects {} arguments, got {}",
                        sig.params.len(),
                        c.args.len()
                    ));
                }
                let mut args = Vec::new();
                for (e, (_, _, ty)) in c.args.iter().zip(&sig.params) {
                    let v = self.expr(e, Some(*ty))?;
                    args.push(format!("{} {}", ty.ir(), v.1));
                }
                let call = format!("call {} @f{}({})", sig.ret.ir(), sig.id, args.join(", "));
                if sig.ret == Ty::Unit {
                    self.emit(&call);
                    Value::unit()
                } else {
                    Value(sig.ret, self.reg(&call))
                }
            }
            Expr::Tuple(t) => {
                plain(&t.attrs)?;
                match t.elems.len() {
                    0 => Value::unit(),
                    2 => {
                        let text = self.expr(&t.elems[0], Some(Ty::Str))?;
                        let flag = self.expr(&t.elems[1], Some(Ty::Bool))?;
                        let pair = Ty::Pair.ir();
                        let a = self.reg(&format!("insertvalue {pair} undef, ptr {}, 0", text.1));
                        Value(
                            Ty::Pair,
                            self.reg(&format!("insertvalue {pair} {a}, i1 {}, 1", flag.1)),
                        )
                    }
                    _ => return Err("unsupported tuple".into()),
                }
            }
            Expr::Field(f) => {
                plain(&f.attrs)?;
                let Member::Unnamed(i) = &f.member else {
                    return Err("expected tuple index".into());
                };
                let ty = match i.index {
                    0 => Ty::Str,
                    1 => Ty::Bool,
                    _ => return Err("invalid pair index".into()),
                };
                let pair = self.expr(&f.base, Some(Ty::Pair))?;
                Value(
                    ty,
                    self.reg(&format!(
                        "extractvalue {} {}, {}",
                        Ty::Pair.ir(),
                        pair.1,
                        i.index
                    )),
                )
            }
            Expr::If(i) => {
                plain(&i.attrs)?;
                let cond = self.expr(&i.cond, Some(Ty::Bool))?;
                let ty = if i.else_branch.is_none() {
                    Some(Ty::Unit)
                } else {
                    expected
                };
                self.branch(
                    cond,
                    |s| s.block(&i.then_branch, ty),
                    |s, ty| match &i.else_branch {
                        Some((_, e)) => s.expr(e, Some(ty)),
                        None => Ok(Value::unit()),
                    },
                )?
            }
            Expr::Unary(u) if matches!(u.op, UnOp::Not(_)) => {
                plain(&u.attrs)?;
                let v = self.expr(&u.expr, Some(Ty::Bool))?;
                Value(Ty::Bool, self.reg(&format!("xor i1 {}, true", v.1)))
            }
            Expr::Binary(b) => self.binary(b, expected)?,
            Expr::While(w) => {
                self.bounded_loop(w)?;
                Value::unit()
            }
            Expr::Assign(a) => {
                plain(&a.attrs)?;
                self.assign(&a.left, &a.right)?;
                Value::unit()
            }
            Expr::Macro(m) => {
                plain(&m.attrs)?;
                self.print(&m.mac)?;
                Value::unit()
            }
            _ => return Err("unsupported expression".into()),
        };
        value.check(expected)
    }

    // Each arm may generate more blocks. The phi predecessors must be the
    // actual exits, not the labels at which the arms began.
    fn branch(
        &mut self,
        cond: Value,
        yes: impl FnOnce(&mut Self) -> Result<Value>,
        no: impl FnOnce(&mut Self, Ty) -> Result<Value>,
    ) -> Result<Value> {
        let left = self.fresh();
        let right = self.fresh();
        let done = self.fresh();
        self.emit(&format!("br i1 {}, label %{left}, label %{right}", cond.1));
        self.label(left);
        let a = yes(self)?;
        let from_a = self.current.clone();
        self.emit(&format!("br label %{done}"));
        self.label(right);
        let b = no(self, a.0)?;
        let from_b = self.current.clone();
        self.emit(&format!("br label %{done}"));
        self.label(done);
        if a.0 == Ty::Unit {
            return Ok(Value::unit());
        }
        Ok(Value(
            a.0,
            self.reg(&format!(
                "phi {} [ {}, %{from_a} ], [ {}, %{from_b} ]",
                a.0.ir(),
                a.1,
                b.1
            )),
        ))
    }

    fn numeric_hint(&self, e: &Expr) -> Option<Ty> {
        match e {
            Expr::Lit(l) => match &l.lit {
                Lit::Int(n) if n.suffix() == "u8" => Some(Ty::U8),
                Lit::Int(n) if n.suffix() == "u64" => Some(Ty::U64),
                _ => None,
            },
            Expr::Path(_) => Some(self.locals[self.lookup(&name(e).ok()?).ok()?].ty),
            Expr::Call(c) => Some(self.signatures.get(&name(&c.func).ok()?)?.ret),
            Expr::Paren(p) => self.numeric_hint(&p.expr),
            Expr::Binary(b) if matches!(b.op, BinOp::Add(_)) => self
                .numeric_hint(&b.left)
                .or_else(|| self.numeric_hint(&b.right)),
            _ => None,
        }
        .filter(|ty| ty.integer())
    }

    fn binary(&mut self, b: &ExprBinary, expected: Option<Ty>) -> Result<Value> {
        plain(&b.attrs)?;
        if matches!(b.op, BinOp::And(_) | BinOp::Or(_)) {
            let cond = self.expr(&b.left, Some(Ty::Bool))?;
            let rhs = |s: &mut Self| s.expr(&b.right, Some(Ty::Bool));
            return if matches!(b.op, BinOp::And(_)) {
                self.branch(cond, rhs, |_, _| Ok(Value(Ty::Bool, "false".into())))
            } else {
                self.branch(cond, |_| Ok(Value(Ty::Bool, "true".into())), |s, _| rhs(s))
            };
        }
        let add = matches!(b.op, BinOp::Add(_));
        let hint = expected
            .filter(|t| add && t.integer())
            .or_else(|| self.numeric_hint(&b.right));
        let a = self.expr(&b.left, hint)?;
        let bval = self.expr(&b.right, Some(a.0))?;
        let ty = a.0.ir();
        if add && a.0.integer() {
            let pair = format!("{{ {ty}, i1 }}");
            let sum = self.reg(&format!(
                "call {pair} @llvm.uadd.with.overflow.{ty}({ty} {}, {ty} {})",
                a.1, bval.1
            ));
            let overflow = self.reg(&format!("extractvalue {pair} {sum}, 1"));
            let fail = self.fresh();
            let ok = self.fresh();
            self.emit(&format!("br i1 {overflow}, label %{fail}, label %{ok}"));
            self.label(fail);
            self.emit("call void @llvm.trap()");
            self.emit("unreachable");
            self.label(ok);
            return Ok(Value(
                a.0,
                self.reg(&format!("extractvalue {pair} {sum}, 0")),
            ));
        }
        let comparable = matches!(a.0, Ty::U8 | Ty::U64 | Ty::Bool | Ty::Str);
        let pred = match b.op {
            BinOp::Eq(_) if comparable => "eq",
            BinOp::Ne(_) if comparable => "ne",
            BinOp::Lt(_) if a.0.integer() => "ult",
            BinOp::Le(_) if a.0.integer() => "ule",
            BinOp::Gt(_) if a.0.integer() => "ugt",
            BinOp::Ge(_) if a.0.integer() => "uge",
            _ => return Err(format!("unsupported binary operation on {:?}", a.0)),
        };
        Ok(Value(
            Ty::Bool,
            self.reg(&format!("icmp {pred} {ty} {}, {}", a.1, bval.1)),
        ))
    }
}
