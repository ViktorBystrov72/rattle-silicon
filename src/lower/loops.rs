//! A loop is accepted only if its back edge strictly increases a local
//! unsigned counter. The last store is emitted here, never by general
//! assignment lowering, which cannot write any active counter.
use super::*;
use syn::{BinOp, ExprWhile, Lit, LitInt};

pub(super) fn integer(e: &Expr) -> Option<&LitInt> {
    match e {
        Expr::Lit(l) if l.attrs.is_empty() => match &l.lit {
            Lit::Int(n) => Some(n),
            _ => None,
        },
        Expr::Paren(p) if p.attrs.is_empty() => integer(&p.expr),
        _ => None,
    }
}

impl Function<'_> {
    pub(super) fn assign(&mut self, lhs: &Expr, rhs: &Expr) -> Result<()> {
        let name = expr::name(lhs)?;
        let index = self.lookup(&name)?;
        let local = &self.locals[index];
        if !local.mutable || self.counters.contains(&index) {
            return Err(format!(
                "cannot assign to immutable binding or active counter {name}"
            ));
        }
        let (ty, slot) = (local.ty, local.slot.clone());
        self.locals[index].constant_init = false;
        let value = self.expr(rhs, Some(ty))?;
        self.emit(&format!("store {} {}, ptr {slot}", ty.ir(), value.1));
        Ok(())
    }

    pub(super) fn bounded_loop(&mut self, w: &ExprWhile) -> Result<()> {
        plain(&w.attrs)?;
        let invalid = "expected while counter < constant with a final counter = counter + 1";
        let Expr::Binary(test) = &*w.cond else {
            return Err(invalid.into());
        };
        if w.label.is_some() || !matches!(test.op, BinOp::Lt(_)) || integer(&test.right).is_none() {
            return Err(invalid.into());
        }
        let name = expr::name(&test.left)?;
        let index = self.lookup(&name)?;
        let local = &self.locals[index];
        // Reject reuse across iterations of an enclosing loop. In particular
        // the literal initializer must run each time control reaches this loop.
        if !local.mutable
            || !local.ty.integer()
            || !local.constant_init
            || local.depth != self.counters.len()
        {
            return Err(format!(
                "expected a fresh mutable integer counter initialized by a literal: {name}"
            ));
        }
        let Some((Stmt::Expr(Expr::Assign(step), _), body)) = w.body.stmts.split_last() else {
            return Err(invalid.into());
        };
        plain(&step.attrs)?;
        let Expr::Binary(add) = &*step.right else {
            return Err(invalid.into());
        };
        if expr::name(&step.left)? != name
            || !matches!(add.op, BinOp::Add(_))
            || expr::name(&add.left)? != name
            || !integer(&add.right).is_some_and(|n| n.base10_digits() == "1")
        {
            return Err(invalid.into());
        }

        let head = self.fresh();
        let run = self.fresh();
        let done = self.fresh();
        self.emit(&format!("br label %{head}"));
        self.label(head.clone());
        let cond = self.expr(&w.cond, Some(Ty::Bool))?;
        self.emit(&format!("br i1 {}, label %{run}, label %{done}", cond.1));
        self.label(run);
        let mark = self.locals.len();
        self.counters.push(index);
        for stmt in body {
            self.statement(stmt)?;
        }
        self.counters.pop();
        self.assign(&step.left, &step.right)?;
        self.locals.truncate(mark);
        self.emit(&format!("br label %{head}"));
        self.label(done);
        Ok(())
    }
}
