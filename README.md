# MiniLang Compiler

A small compiler written in Python 3.8+ with no external libraries.

```
source -> lexer -> parser -> semantic analyser -> three-address code
       -> optimizer -> stack-machine assembly -> virtual machine
```

## Browser interface

```
python app.py
```

The page opens in your browser. Write code, press Run (Ctrl+Enter) and click a tab to see that phase.
It works offline and only on your own computer. Files: `app.py` (server), `interface.html` (page).

## Put it online

Upload `index.html` to a GitHub repository and turn on GitHub Pages. That one file holds the page
and the compiler; Python runs in the visitor's browser through Pyodide, so no server is needed.
After changing `minilang.py` or `interface.html`, run `python build_web.py` and upload it again.

## Command line

```
python minilang.py examples/demo.mini              compile and run
python minilang.py examples/optimize.mini --all    show every phase
python -m unittest -v                              run the tests
```

| Option | Shows |
|---|---|
| `--tokens` | token list (line:column, kind, value) |
| `--ast` | abstract syntax tree |
| `--symbols` | symbol table |
| `--tac` | three-address code |
| `--opt` | optimized three-address code |
| `--asm` | generated assembly |
| `--all` | all of the above |
| `--no-opt` | (skips the optimizer) |
| `--no-run` | (compiles without running) |

## Phases (all in `minilang.py`)

1. **Lexer** (`tokenize`): one regular expression with a named group per token kind.
2. **Parser** (`Parser`): recursive descent; recovers from errors in panic mode, so several errors are reported in one run.
3. **Semantic analyser** (`SemanticAnalyzer`): nested scopes, type checking, int to float conversion, function calls, missing returns, unused variables.
4. **Intermediate code** (`TacGenerator`): three-address code; `&&` and `||` short-circuit.
5. **Optimizer** (`optimize`): constant folding, constant and copy propagation, algebraic simplification, dead code elimination.
6. **Code generator** (`generate_code`): assembly for a stack machine, executed by the VM (`run`).

## Language

- Types: `int` (64-bit), `float`, `bool`, `string`; `void` for functions only
- Statements: declaration, assignment (`= += -= *= /= %= ++ --`), `if`/`else`, `while`, `for`, `break`, `continue`, `return`, `print(...)`, `read(x)`
- Functions with parameters and recursion; they can be called before their definition
- Comments: `// line` and `/* block */`
- Statements outside functions are the main program and run top to bottom
- A function can use a global variable declared above it
- Not supported: arrays, structs, nested functions

## Grammar (EBNF)

```
program     = { function | statement } ;
function    = ( type | "void" ) ID "(" [ param { "," param } ] ")" block ;
param       = type ID ;
type        = "int" | "float" | "bool" | "string" ;
block       = "{" { statement } "}" ;
statement   = block
            | declaration ";"
            | assignment ";"
            | call ";"
            | "if" "(" expr ")" statement [ "else" statement ]
            | "while" "(" expr ")" statement
            | "for" "(" [ declaration | assignment ] ";" [ expr ] ";" [ assignment ] ")" statement
            | "break" ";" | "continue" ";" | "return" [ expr ] ";"
            | "print" "(" [ arguments ] ")" ";"
            | "read" "(" ID ")" ";" ;
declaration = type ID [ "=" expr ] ;
assignment  = ID ( "=" | "+=" | "-=" | "*=" | "/=" | "%=" ) expr | ID ( "++" | "--" ) ;
call        = ID "(" [ arguments ] ")" ;
arguments   = expr { "," expr } ;

expr        = and { "||" and } ;
and         = equality { "&&" equality } ;
equality    = relation { ( "==" | "!=" ) relation } ;
relation    = sum { ( "<" | ">" | "<=" | ">=" ) sum } ;
sum         = term { ( "+" | "-" ) term } ;
term        = unary { ( "*" | "/" | "%" ) unary } ;
unary       = ( "-" | "!" ) unary | primary ;
primary     = INT | FLOAT | STRING | "true" | "false" | ID | call | "(" expr ")" ;
```
