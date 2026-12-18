"""Go -> JIR recursive-descent frontend."""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from ..ir import (
    ArrayDecl,
    ArrayLit,
    Assign,
    AugAssign,
    BinOp,
    BoolLit,
    Break,
    Call,
    ConstDecl,
    Continue,
    ConvertOptions,
    Expr,
    ExprStmt,
    FieldAccess,
    FieldAssign,
    FloatLit,
    ForRange,
    FuncDecl,
    If,
    Index,
    IndexAssign,
    IntLit,
    Module,
    Param,
    Print,
    Return,
    Stmt,
    StrLit,
    StructDef,
    StructLit,
    Switch,
    UnaryOp,
    Var,
    VarDecl,
    While,
)
from .lexer_base import TokenStream, parse_int_literal, tokenize

_GO_BUILTIN_TYPES = frozenset({
    "int", "int8", "int16", "int32", "int64",
    "uint", "uint8", "uint16", "uint32", "uint64", "uintptr",
    "float32", "float64", "byte", "rune", "bool", "string", "any",
})


class GoParser:
    def __init__(self, source: str, options: ConvertOptions):
        self.opts = options
        self.mod = Module(source_lang="go", word_width=options.word_width)
        self.ts = TokenStream(tokenize(source, backtick_strings=True, preserve_newlines=True))
        self.struct_names: set[str] = set()
        self.recv_methods: Dict[str, set[str]] = {}
        self.var_types: Dict[str, str] = {}
        self.tmp_n = 0

    def _fresh(self, p: str) -> str:
        self.tmp_n += 1
        return f"_{p}_{self.tmp_n}"

    def parse(self) -> Module:
        while not self.ts.eof():
            self.ts.skip_newlines()
            if self.ts.eof():
                break
            self._parse_top()
        return self.mod

    def _skip_stmt_sep(self) -> None:
        while self.ts.cur().kind == "NL" or self.ts.at(";"):
            self.ts.bump()

    def _at_stmt_end(self) -> bool:
        return self.ts.eof() or self.ts.cur().kind == "NL" or self.ts.at(";") or self.ts.at("}")

    def _skip_go_type(self) -> str:
        """Consume a Go type expression and return its base name."""
        while self.ts.match("*"):
            pass
        if self.ts.match("["):
            while not self.ts.eof() and not self.ts.match("]"):
                self.ts.bump()
            return "slice_" + self._skip_go_type()
        if self.ts.match("map"):
            self.ts.skip_balanced("[", "]")
            self._skip_go_type()
            return "map"
        if self.ts.match("chan"):
            self._skip_go_type()
            return "chan"
        if self.ts.match("func"):
            self.ts.skip_balanced("(", ")")
            if self.ts.at("("):
                self.ts.skip_balanced("(", ")")
            elif self.ts.cur().kind == "IDENT":
                self.ts.bump()
            return "func"
        if self.ts.match("interface") or self.ts.match("struct"):
            if self.ts.at("{"):
                self.ts.skip_balanced("{", "}")
            return "word"
        if self.ts.match("..."):
            return self._skip_go_type()
        if self.ts.cur().kind == "IDENT":
            name = self.ts.bump().text
            if self.ts.match(".") and self.ts.cur().kind == "IDENT":
                name = self.ts.bump().text
            return name
        return "word"

    def _parse_top(self) -> None:
        if self.ts.match("package"):
            if self.ts.cur().kind == "IDENT":
                self.ts.bump()
            self._skip_stmt_sep()
            return

        if self.ts.match("import"):
            if self.ts.at("("):
                self.ts.skip_balanced("(", ")")
            else:
                while not self._at_stmt_end():
                    self.ts.bump()
            self._skip_stmt_sep()
            return

        if self.ts.match("const"):
            self._parse_const_block()
            return

        if self.ts.match("var"):
            self._parse_var_top()
            return

        if self.ts.match("type"):
            self._parse_type_decl()
            return

        if self.ts.match("func"):
            self._parse_func()
            return

        self.ts.bump()

    def _parse_const_block(self) -> None:
        iota = 0
        last_expr: Optional[Expr] = None

        def parse_one() -> None:
            nonlocal iota, last_expr
            if self.ts.cur().kind != "IDENT":
                return
            name = self.ts.bump().text
            if not self.ts.at("=") and not self._at_stmt_end() and not self.ts.at(")"):
                self._skip_go_type()
            if self.ts.match("="):
                ex = self._expr(iota_val=iota)
                last_expr = ex
            else:
                ex = IntLit(iota) if last_expr is not None else IntLit(iota)
            self.mod.consts.append(ConstDecl(name, ex))
            iota += 1

        if self.ts.match("("):
            while not self.ts.eof() and not self.ts.at(")"):
                self.ts.skip_newlines()
                if self.ts.at(")"):
                    break
                parse_one()
                self._skip_stmt_sep()
            self.ts.match(")")
        else:
            parse_one()
        self._skip_stmt_sep()

    def _parse_var_top(self) -> None:
        def parse_one() -> None:
            if self.ts.cur().kind != "IDENT":
                return
            name = self.ts.bump().text
            if not self.ts.at("=") and not self._at_stmt_end() and not self.ts.at(")"):
                self._skip_go_type()
            val: Expr = IntLit(0)
            if self.ts.match("="):
                val = self._expr()
            self.mod.top_stmts.append(VarDecl(name, val, mutable=True))

        if self.ts.match("("):
            while not self.ts.eof() and not self.ts.at(")"):
                self.ts.skip_newlines()
                if self.ts.at(")"):
                    break
                parse_one()
                self._skip_stmt_sep()
            self.ts.match(")")
        else:
            parse_one()
        self._skip_stmt_sep()

    def _parse_type_decl(self) -> None:
        if self.ts.cur().kind != "IDENT":
            return
        name = self.ts.bump().text
        if self.ts.match("struct"):
            self.struct_names.add(name)
            self.recv_methods.setdefault(name, set())
            fields: List[Tuple[str, str]] = []
            if self.ts.match("{"):
                while not self.ts.eof() and not self.ts.at("}"):
                    self.ts.skip_newlines()
                    if self.ts.at("}"):
                        break
                    fnames: List[str] = []
                    if self.ts.cur().kind == "IDENT":
                        fnames.append(self.ts.bump().text)
                        while self.ts.match(",") and self.ts.cur().kind == "IDENT":
                            fnames.append(self.ts.bump().text)
                        fty = self._skip_go_type()
                        # Skip struct tags
                        if self.ts.cur().kind == "STR":
                            self.ts.bump()
                        for fn in fnames:
                            fields.append((fn, fty))
                    else:
                        self.ts.bump()
                    self._skip_stmt_sep()
                self.ts.match("}")
            if fields:
                self.mod.structs.append(StructDef(name, fields))
        else:
            while not self._at_stmt_end():
                self.ts.bump()
        self._skip_stmt_sep()

    def _parse_param_list(self) -> List[Param]:
        """Parse Go parameter list supporting grouped types like `(a, b int, c int)`."""
        params: List[Param] = []
        self.ts.expect("(")
        pending_names: List[str] = []
        while not self.ts.eof() and not self.ts.at(")"):
            self.ts.skip_newlines()
            if self.ts.at(")"):
                break
            if self.ts.cur().kind == "IDENT":
                tok = self.ts.bump().text
                if self.ts.at(","):
                    pending_names.append(tok)
                    self.ts.bump()
                    continue
                if self.ts.at(")"):
                    # Unnamed single type or leftover
                    pending_names.append(tok)
                    for pn in pending_names:
                        params.append(Param(pn, "word"))
                    pending_names = []
                    break
                # Next token is the type for `pending_names + [tok]`
                pending_names.append(tok)
                pty = self._skip_go_type()
                for pn in pending_names:
                    self.var_types[pn] = pty
                    params.append(Param(pn, pty if pty in self.struct_names else "word"))
                pending_names = []
                self.ts.match(",")
            else:
                self.ts.bump()
        self.ts.expect(")")
        return params

    def _parse_func(self) -> None:
        prev_vt = self.var_types
        self.var_types = {}

        recv_type: Optional[str] = None
        recv_name: Optional[str] = None
        # Method receiver: func (p *Point) Name(...)
        if self.ts.at("("):
            rparams = self._parse_param_list()
            if rparams:
                recv_name = rparams[0].name
                recv_type = self.var_types.get(recv_name, "word")

        if self.ts.cur().kind != "IDENT":
            self.var_types = prev_vt
            return
        raw_name = self.ts.bump().text
        params = self._parse_param_list()
        if recv_type and recv_name:
            self.recv_methods.setdefault(recv_type, set()).add(raw_name)
            params = [Param(recv_name, recv_type if recv_type in self.struct_names else "word")] + params

        # Optional return type(s) before '{'
        is_void = True
        if not self.ts.at("{"):
            is_void = False
            if self.ts.at("("):
                self.ts.skip_balanced("(", ")")
            else:
                self._skip_go_type()

        body = self._parse_block()
        self.var_types = prev_vt
        fname = f"{recv_type}_{raw_name}" if recv_type else raw_name
        self.mod.functions.append(FuncDecl(name=fname, params=params, return_type="word", body=body, is_void=is_void))

    def _parse_block(self) -> List[Stmt]:
        stmts: List[Stmt] = []
        self.ts.skip_newlines()
        self.ts.expect("{")
        while not self.ts.eof() and not self.ts.at("}"):
            self.ts.skip_newlines()
            if self.ts.at("}"):
                break
            stmts.extend(self._parse_stmt())
            self._skip_stmt_sep()
        self.ts.match("}")
        return stmts

    def _parse_stmt(self) -> List[Stmt]:
        if self.ts.match(";"):
            return []

        if self.ts.match("return"):
            if self._at_stmt_end():
                return [Return(IntLit(0))]
            ex = self._expr()
            # Drop additional Go multi-return values if present
            while self.ts.match(","):
                self._expr()
            return [Return(ex)]

        if self.ts.match("break"):
            return [Break()]

        if self.ts.match("continue"):
            return [Continue()]

        if self.ts.match("var"):
            return self._parse_local_var()

        if self.ts.match("const"):
            name = self.ts.bump().text if self.ts.cur().kind == "IDENT" else "_c"
            if not self.ts.at("="):
                self._skip_go_type()
            val = self._expr() if self.ts.match("=") else IntLit(0)
            return [VarDecl(name, val, mutable=False)]

        if self.ts.match("if"):
            return self._parse_if()

        if self.ts.match("for"):
            return self._parse_for()

        if self.ts.match("switch"):
            return [self._parse_switch()]

        if self.ts.match("defer"):
            # Skip deferred call expression
            while not self._at_stmt_end():
                self.ts.bump()
            return []

        return self._parse_simple_stmt()

    def _parse_local_var(self) -> List[Stmt]:
        names: List[str] = []
        if self.ts.cur().kind == "IDENT":
            names.append(self.ts.bump().text)
            while self.ts.match(",") and self.ts.cur().kind == "IDENT":
                names.append(self.ts.bump().text)
        ty = "word"
        if not self.ts.at("=") and not self._at_stmt_end():
            ty = self._skip_go_type()
        vals: List[Expr] = []
        if self.ts.match("="):
            vals.append(self._expr())
            while self.ts.match(","):
                vals.append(self._expr())
        out: List[Stmt] = []
        for idx, nm in enumerate(names):
            v = vals[idx] if idx < len(vals) else IntLit(0)
            self.var_types[nm] = ty
            if isinstance(v, ArrayLit):
                out.append(ArrayDecl(nm, v.elements, len(v.elements)))
            else:
                out.append(VarDecl(nm, v, mutable=True))
        return out

    def _parse_simple_stmt(self, allow_struct_lit: bool = True) -> List[Stmt]:
        # Collect comma-separated LHS expressions (supports `a, b := 1, 2` and `a, b = b, a + b`)
        lhs_list: List[Expr] = [self._expr(allow_struct_lit=allow_struct_lit)]
        while self.ts.match(","):
            lhs_list.append(self._expr(allow_struct_lit=allow_struct_lit))

        if self.ts.match(":="):
            rhs_list = [self._expr(allow_struct_lit=allow_struct_lit)]
            while self.ts.match(","):
                rhs_list.append(self._expr(allow_struct_lit=allow_struct_lit))
            out: List[Stmt] = []
            for l_ex, r_ex in zip(lhs_list, rhs_list):
                if isinstance(l_ex, Var) and l_ex.name != "_":
                    if isinstance(r_ex, StructLit):
                        self.var_types[l_ex.name] = r_ex.struct_name
                    if isinstance(r_ex, ArrayLit):
                        out.append(ArrayDecl(l_ex.name, r_ex.elements, len(r_ex.elements)))
                    else:
                        out.append(VarDecl(l_ex.name, r_ex, mutable=True))
            return out

        if self.ts.match("="):
            rhs_list = [self._expr(allow_struct_lit=allow_struct_lit)]
            while self.ts.match(","):
                rhs_list.append(self._expr(allow_struct_lit=allow_struct_lit))
            if len(lhs_list) > 1 and len(lhs_list) == len(rhs_list):
                # Parallel tuple assignment via temps: a, b = b, a+b
                out = []
                tmps: List[str] = []
                for r_ex in rhs_list:
                    tn = self._fresh("go_t")
                    tmps.append(tn)
                    out.append(VarDecl(tn, r_ex, mutable=False))
                for l_ex, tn in zip(lhs_list, tmps):
                    out.extend(self._make_assign(l_ex, Var(tn)))
                return out
            return self._make_assign(lhs_list[0], rhs_list[0])

        if self.ts.at_any(("++", "--")):
            op = "+" if self.ts.bump().text == "++" else "-"
            if isinstance(lhs_list[0], Var):
                return [AugAssign(lhs_list[0].name, op, IntLit(1))]
            return []

        aug_ops = {
            "+=": "+", "-=": "-", "*=": "*", "/=": "/", "%=": "%",
            "&=": "&", "|=": "|", "^=": "^", "<<=": "<<", ">>=": ">>",
        }
        if self.ts.cur().text in aug_ops:
            op = aug_ops[self.ts.bump().text]
            rhs = self._expr(allow_struct_lit=allow_struct_lit)
            l0 = lhs_list[0]
            if isinstance(l0, Var):
                return [AugAssign(l0.name, op, rhs)]
            if isinstance(l0, FieldAccess) and isinstance(l0.target, Var):
                return [FieldAssign(l0.target.name, l0.field_name, BinOp(op, l0, rhs))]
            if isinstance(l0, Index) and isinstance(l0.target, Var):
                return [IndexAssign(l0.target.name, l0.index, BinOp(op, l0, rhs))]
            return []

        # fmt.Println / println -> Print
        l0 = lhs_list[0]
        if isinstance(l0, Call) and l0.callee in ("_go_print", "println", "print"):
            if not l0.args:
                return [Print(IntLit(0))]
            return [Print(a) for a in l0.args]
        return [ExprStmt(l0)]

    def _make_assign(self, lhs: Expr, rhs: Expr) -> List[Stmt]:
        if isinstance(lhs, Var):
            if lhs.name == "_":
                return []
            return [Assign(lhs.name, rhs)]
        if isinstance(lhs, Index) and isinstance(lhs.target, Var):
            return [IndexAssign(lhs.target.name, lhs.index, rhs)]
        if isinstance(lhs, FieldAccess) and isinstance(lhs.target, Var):
            return [FieldAssign(lhs.target.name, lhs.field_name, rhs)]
        return [ExprStmt(rhs)]

    def _parse_if(self) -> List[Stmt]:
        pre: List[Stmt] = []
        # Check for Go `if init; cond { ... }`
        saved = self.ts.pos
        # Quick scan for ';' before '{'
        has_init = False
        scan = self.ts.pos
        while scan < len(self.ts.tokens):
            tt = self.ts.tokens[scan].text
            if tt == "{":
                break
            if tt == ";":
                has_init = True
                break
            scan += 1
        if has_init:
            pre = self._parse_simple_stmt(allow_struct_lit=False)
            self.ts.expect(";")
        else:
            self.ts.pos = saved

        cond = self._expr(allow_struct_lit=False)
        then_b = self._parse_block()
        elifs: List[Tuple[Expr, List[Stmt]]] = []
        else_b: List[Stmt] = []
        while self.ts.match("else"):
            if self.ts.match("if"):
                ec = self._expr(allow_struct_lit=False)
                eb = self._parse_block()
                elifs.append((ec, eb))
            else:
                else_b = self._parse_block()
                break
        return pre + [If(cond=cond, then_body=then_b, elifs=elifs, else_body=else_b)]

    def _parse_for(self) -> List[Stmt]:
        # Form 1: infinite `for { ... }`
        if self.ts.at("{"):
            return [While(cond=BoolLit(True), body=self._parse_block())]

        # Scan header tokens up to '{' to distinguish 3-clause / range / while-style
        has_semi = False
        has_range = False
        scan = self.ts.pos
        while scan < len(self.ts.tokens) and self.ts.tokens[scan].text != "{":
            if self.ts.tokens[scan].text == ";":
                has_semi = True
            if self.ts.tokens[scan].text == "range":
                has_range = True
            scan += 1

        if has_range:
            # `for i := range N` or `for i, v := range arr`
            var1 = self.ts.bump().text if self.ts.cur().kind == "IDENT" else "_i"
            var2: Optional[str] = None
            if self.ts.match(",") and self.ts.cur().kind == "IDENT":
                var2 = self.ts.bump().text
            self.ts.match(":=")
            self.ts.match("=")
            self.ts.expect("range")
            target = self._expr(allow_struct_lit=False)
            body = self._parse_block()
            idx_var = var1 if var1 != "_" else self._fresh("ri")
            if isinstance(target, Var) and var2 and var2 != "_":
                body = [VarDecl(var2, Index(target, Var(idx_var)), mutable=True)] + body
                end_ex: Expr = Call("_builtin_len", [target])
            elif isinstance(target, Var) and not var2:
                # Could be integer N or slice variable; check if known integer or array
                end_ex = target
            else:
                end_ex = target
            return [ForRange(var=idx_var, start=IntLit(0), end=end_ex, body=body)]

        if has_semi:
            # 3-clause: `for init; cond; post { ... }`
            init_s: List[Stmt] = []
            if not self.ts.at(";"):
                init_s = self._parse_simple_stmt(allow_struct_lit=False)
            self.ts.expect(";")
            cond: Expr = BoolLit(True)
            if not self.ts.at(";"):
                cond = self._expr(allow_struct_lit=False)
            self.ts.expect(";")
            post_s: List[Stmt] = []
            if not self.ts.at("{"):
                post_s = self._parse_simple_stmt(allow_struct_lit=False)
            body = self._parse_block()
            return init_s + [While(cond=cond, body=body, step=post_s)]

        # Condition-only `for cond { ... }`
        cond = self._expr(allow_struct_lit=False)
        return [While(cond=cond, body=self._parse_block())]

    def _parse_switch(self) -> Switch:
        tagless = self.ts.at("{")
        subj: Expr = BoolLit(True) if tagless else self._expr(allow_struct_lit=False)
        cases: List[Tuple[List[Expr], List[Stmt]]] = []
        default_b: List[Stmt] = []
        self.ts.expect("{")
        while not self.ts.eof() and not self.ts.at("}"):
            self.ts.skip_newlines()
            if self.ts.at("}"):
                break
            if self.ts.match("case"):
                vals = [self._expr()]
                while self.ts.match(","):
                    vals.append(self._expr())
                self.ts.expect(":")
                body: List[Stmt] = []
                while not self.ts.eof() and not self.ts.at_any(("case", "default", "}")):
                    self.ts.skip_newlines()
                    if self.ts.at_any(("case", "default", "}")):
                        break
                    body.extend(self._parse_stmt())
                    self._skip_stmt_sep()
                cases.append((vals, body))
            elif self.ts.match("default"):
                self.ts.expect(":")
                while not self.ts.eof() and not self.ts.at_any(("case", "default", "}")):
                    self.ts.skip_newlines()
                    if self.ts.at_any(("case", "default", "}")):
                        break
                    default_b.extend(self._parse_stmt())
                    self._skip_stmt_sep()
            else:
                self.ts.bump()
        self.ts.match("}")
        return Switch(expr=subj, cases=cases, default_body=default_b)

    # --- Expressions ---

    def _expr(self, allow_struct_lit: bool = True, iota_val: Optional[int] = None) -> Expr:
        return self._logor(allow_struct_lit, iota_val)

    def _logor(self, allow_sl: bool, iota_val: Optional[int]) -> Expr:
        left = self._logand(allow_sl, iota_val)
        while self.ts.match("||"):
            left = BinOp("||", left, self._logand(allow_sl, iota_val))
        return left

    def _logand(self, allow_sl: bool, iota_val: Optional[int]) -> Expr:
        left = self._cmp(allow_sl, iota_val)
        while self.ts.match("&&"):
            left = BinOp("&&", left, self._cmp(allow_sl, iota_val))
        return left

    def _cmp(self, allow_sl: bool, iota_val: Optional[int]) -> Expr:
        left = self._add(allow_sl, iota_val)
        while self.ts.at_any(("==", "!=", "<", "<=", ">", ">=")):
            op = self.ts.bump().text
            left = BinOp(op, left, self._add(allow_sl, iota_val))
        return left

    def _add(self, allow_sl: bool, iota_val: Optional[int]) -> Expr:
        left = self._mul(allow_sl, iota_val)
        while self.ts.at_any(("+", "-", "|", "^")):
            op = self.ts.bump().text
            left = BinOp(op, left, self._mul(allow_sl, iota_val))
        return left

    def _mul(self, allow_sl: bool, iota_val: Optional[int]) -> Expr:
        left = self._unary(allow_sl, iota_val)
        while self.ts.at_any(("*", "/", "%", "<<", ">>", "&")):
            op = self.ts.bump().text
            left = BinOp(op, left, self._unary(allow_sl, iota_val))
        return left

    def _unary(self, allow_sl: bool, iota_val: Optional[int]) -> Expr:
        if self.ts.match("!"):
            return UnaryOp("!", self._unary(allow_sl, iota_val))
        if self.ts.match("-"):
            return UnaryOp("-", self._unary(allow_sl, iota_val))
        if self.ts.match("+"):
            return UnaryOp("+", self._unary(allow_sl, iota_val))
        if self.ts.match("^"):  # Go bitwise NOT is unary ^
            return UnaryOp("~", self._unary(allow_sl, iota_val))
        if self.ts.match("&") or self.ts.match("*"):
            return self._unary(allow_sl, iota_val)
        return self._postfix(allow_sl, iota_val)

    def _postfix(self, allow_sl: bool, iota_val: Optional[int]) -> Expr:
        expr = self._primary(allow_sl, iota_val)
        while not self.ts.eof():
            if self.ts.match("["):
                idx = self._expr()
                self.ts.expect("]")
                expr = Index(expr, idx)
            elif self.ts.match("."):
                if self.ts.cur().kind == "IDENT":
                    fld = self.ts.bump().text
                    if self.ts.match("("):
                        args = self._call_args()
                        if isinstance(expr, Var):
                            if expr.name == "fmt" and fld in ("Println", "Print", "Printf"):
                                if fld == "Printf" and len(args) >= 2 and isinstance(args[0], StrLit):
                                    args = args[1:]
                                expr = Call("_go_print", args)
                                continue
                            if expr.name == "math":
                                mmap = {"Abs": "_builtin_abs", "Min": "_builtin_min", "Max": "_builtin_max", "Pow": "_builtin_pow", "Sqrt": "_builtin_sqrt"}
                                if fld in mmap:
                                    expr = Call(mmap[fld], args)
                                    continue
                            ty = self.var_types.get(expr.name)
                            if ty and fld in self.recv_methods.get(ty, set()):
                                expr = Call(f"{ty}_{fld}", [expr] + args)
                                continue
                        expr = Call(fld, args)
                    else:
                        expr = FieldAccess(expr, fld)
            elif self.ts.match("("):
                args = self._call_args()
                if isinstance(expr, Var):
                    if expr.name in _GO_BUILTIN_TYPES and len(args) == 1:
                        expr = args[0]  # Go type conversion int64(x)
                    elif expr.name == "len":
                        expr = Call("_builtin_len", args)
                    elif expr.name == "min":
                        expr = Call("_builtin_min", args)
                    elif expr.name == "max":
                        expr = Call("_builtin_max", args)
                    else:
                        expr = Call(expr.name, args)
            else:
                break
        return expr

    def _call_args(self) -> List[Expr]:
        args: List[Expr] = []
        while not self.ts.eof() and not self.ts.at(")"):
            self.ts.skip_newlines()
            if self.ts.at(")"):
                break
            args.append(self._expr())
            self.ts.match(",")
        self.ts.expect(")")
        return args

    def _primary(self, allow_sl: bool, iota_val: Optional[int]) -> Expr:
        t = self.ts.cur()
        if t.kind == "INT":
            self.ts.bump()
            v, is_hex = parse_int_literal(t.text)
            return IntLit(v, hex_hint=is_hex)
        if t.kind == "FLOAT":
            self.ts.bump()
            return FloatLit(float(t.text.replace("_", "")))
        if t.kind == "STR":
            self.ts.bump()
            return StrLit(t.text)
        if t.kind == "CHAR":
            self.ts.bump()
            return IntLit(ord(t.text) if t.text else 0)
        if t.text == "true":
            self.ts.bump()
            return BoolLit(True)
        if t.text == "false":
            self.ts.bump()
            return BoolLit(False)
        if t.text == "nil":
            self.ts.bump()
            return IntLit(0)
        if t.text == "iota" and iota_val is not None:
            self.ts.bump()
            return IntLit(iota_val)
        if t.text == "(":
            self.ts.bump()
            ex = self._expr(iota_val=iota_val)
            self.ts.expect(")")
            return ex

        # Go slice/array literal: `[]int{1, 2, 3}` or `[4]int{1, 2, 3, 4}`
        if t.text == "[":
            self.ts.bump()
            while not self.ts.eof() and not self.ts.match("]"):
                self.ts.bump()
            self._skip_go_type()
            elems: List[Expr] = []
            if self.ts.match("{"):
                while not self.ts.eof() and not self.ts.at("}"):
                    self.ts.skip_newlines()
                    if self.ts.at("}"):
                        break
                    elems.append(self._expr())
                    self.ts.match(",")
                self.ts.expect("}")
            return ArrayLit(elems)

        if t.kind == "IDENT":
            name = self.ts.bump().text
            # Struct literal: `Point{x: 3, y: 4}` or `Point{3, 4}`
            if allow_sl and name in self.struct_names and self.ts.at("{"):
                self.ts.bump()
                fields: List[Tuple[str, Expr]] = []
                pos_vals: List[Expr] = []
                while not self.ts.eof() and not self.ts.at("}"):
                    self.ts.skip_newlines()
                    if self.ts.at("}"):
                        break
                    if self.ts.cur().kind == "IDENT" and self.ts.peek().text == ":":
                        fn = self.ts.bump().text
                        self.ts.bump()
                        fields.append((fn, self._expr()))
                    else:
                        pos_vals.append(self._expr())
                    self.ts.match(",")
                self.ts.expect("}")
                if pos_vals and not fields:
                    sdef = next((s for s in self.mod.structs if s.name == name), None)
                    fnames = [f for f, _ in sdef.fields] if sdef else [f"f{i}" for i in range(len(pos_vals))]
                    fields = [(fnames[i], pos_vals[i]) for i in range(min(len(fnames), len(pos_vals)))]
                return StructLit(name, fields)
            return Var(name)

        self.ts.bump()
        return IntLit(0)


def parse_go(source: str, options: ConvertOptions) -> Module:
    """Parse Go source into JIR."""
    return GoParser(source, options).parse()
