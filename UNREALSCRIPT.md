# UnrealScript compilation support

This document describes the UnrealScript features currently implemented by Willow Package Builder (WPB). It is a compatibility guide, not a complete UnrealScript language reference.

“Not yet implemented” means the feature may be valid UnrealScript but cannot currently be compiled by WPB. Native C++ implementation is outside the scope of the UnrealScript compiler.

See [USAGE.md](USAGE.md) for package configuration, reference packages, and YAML object definitions.

## Compiled classes and reference declarations

WPB handles two different uses of UnrealScript source:

- **Compiled packages:** WPB constructs class/property exports, default objects, and function bytecode from your source.
- **Reference packages:** WPB reads declarations and defaults to resolve types, members, native function indexes, and operator precedence. It does not compile their function bodies.

A feature appearing in a reference dump does not mean WPB can compile that feature in a custom class. Replication blocks are not compiled. State support and its limitations are described below.

The availability of a bytecode opcode or payload class also does not imply that the source compiler supports the corresponding language feature.

## Preprocessor macros and includes

WPB supports file-local macro definitions, parameter substitution, nested
expansion, and multiline definitions using trailing backslashes.

```uc
`define SCALE_DAMAGE(Value) (`Value * 2.0)
```

Use `include` to insert another file and share its macro definitions:

```uc
`include(DamageMacros.uci)
```

Bare filenames resolve from the current package's `Classes` directory.
Paths containing directories resolve from the directory containing the
package directories:

```uc
`include(SharedPackage/Classes/DamageMacros.uci)
```

Includes are processed in order. Macros defined before an include are
available inside it, and macros defined by the included file remain
available afterward. Nested includes are supported; missing files,
include cycles, and excessive nesting produce compilation errors.

For multiline definitions, preserve whitespace between the macro name
and its body:

```uc
`define MY_FUNCTION \
function Example() \
{ \
}
```

Diagnostics preserve included-file locations. Errors from expanded macro
text point to the macro invocation.

## Classes

| Feature                                           | Current status                                                       |
| ------------------------------------------------- | -------------------------------------------------------------------- |
| Classes extending an existing class               | Implemented                                                          |
| Qualified class names and inherited member lookup | Implemented                                                          |
| `within` class constraints                        | Implemented                                                          |
| Class default objects                             | Implemented                                                          |
| Class modifiers                                   | See below                                                            |
| `implements(...)` for existing interfaces         | Implemented with method signature checks                             |
| New root classes without a superclass             | Not yet implemented                                                  |
| Compiling interfaces                              | Implemented for scripted interface declarations and bodyless methods |
| Native class implementation                       | Not compiled; native declarations belong in reference packages       |
| States and state-specific functions               | See [States](#states)                                                |
| Replication blocks                                | Not yet implemented                                                  |

Bodyless scripted function declarations are supported, including in concrete classes. Interface methods must be bodyless. Abstract classes can be emitted but cannot be explicitly constructed.

### Class modifiers

- Construction and placement include `abstract`, `editinlinenew`,
  `noteditinlinenew`, `placeable`, and `notplaceable`.
- Persistence and configuration include `transient`, `nontransient`
  (`notransient` is also accepted), `config(Name)`, `config(inherit)`,
  `perobjectconfig`, and `perobjectlocalized`. A child without an explicit
  config name inherits its parent's name.
- Editor metadata includes `classgroup`, `hidecategories`, `showcategories`,
  `collapsecategories`, `dontcollapsecategories`, `autoexpandcategories`,
  `autocollapsecategories`, `dontautocollapsecategories`, `dontsortcategories`,
  and `forcescriptorder(true|false)`.
- `noexport` emits the C++ header export flag. The class still has a UPK export.

Calls through interfaces, object-to-interface casts, and interface comparisons
with `None` are supported. `QueryInterface(class'SomeInterface')` uses the class
literal to infer the result type. Custom interface exports are supported;
serializing explicit interface property values remains unsupported.

## States

Classes can declare `state` and `simulated state` blocks containing scripted
functions and events. A state with the same name as an ancestor state inherits
from it automatically. WPB links inherited state-function overrides and emits
probe masks using the target game's probe table.

An unqualified call in a state function can resolve to a state function.
`super.Function()` can reach an inherited state implementation.
`global.Function()` selects the class implementation, and
`super(ClassName).Function()` selects a class implementation through the
named ancestor.

Explicit state inheritance (`state A extends B`), `auto` and editable
states, `ignores`, executable state code, and state labels remain unsupported.

State functions can also override class-level functions. State overrides may
differ in their `simulated` modifier, and compatible overrides may use either
the `function` or `event` keyword.

## Properties, enums, and structs

The property builder can emit fields of these types:

- `int`, `byte`, `float`, `bool`, `string`, and `name`.
- Object references and bounded class references (`class<SomeClass>`).
- Enums and structs.
- Dynamic arrays and fixed-size arrays, subject to the element type's implementation.

Custom enums, struct declarations, and struct inheritance are implemented. Struct modifiers currently accepted for compiled structs are `export`, `noexport`, `transient`, `atomic`, `immutable`, `strictconfig`, `immutablewhencooked`, and `atomicwhencooked`.

Native structs can be described by reference declarations and used by value construction where their layout is implemented. WPB does not compile a new native struct implementation.

Enum property types can use `EnumName` within the declaring class hierarchy.
Outside that hierarchy, use `ClassName.EnumName` or
`PackageName.ClassName.EnumName`.

Reference packages accept otherwise unqualified enum types when they can be
resolved unambiguously.

### Variable modifiers

WPB accepts these modifiers on compiled fields:

- Access and initialization include `const`, `init`, `public`, `private`,
  `protected`, `privatewrite`, and `protectedwrite`.
- Persistence and configuration include `transient`, `duplicatetransient`,
  `config`, `globalconfig`, and `localized`. Classes with config fields need
  an explicit or inherited config name.
- Editor and export flags include `editconst`, `editinline`, `export`, `noexport`,
  `instanced`, `editoronly`, `noclear`, `noimport`, `serializetext`,
  `databinding`, `editfixedsize`, `edithide`, `edittextbox`, `nontransactional`,
  `interp`, `input`, and `deprecated`.

These flags are emitted as metadata. Editor behavior and config or localization
file loading have not been verified in game. `editoronly` emits the flag and
does not perform a separate stripping pass. `repnotify`, `repretry`,
`crosslevelactive`, and `crosslevelpassive` are unsupported. Compiling a
`native` field raises an error.

#### Gearbox attributes

Use `var attribute float Value;` for a scalar class field. `byte` and `int`
are also supported. WPB generates the effective field, a linked
`ValueBaseValue`, and a `ValueModifierStack`. Reference packages must provide
the `Core.AttributeModifier` declaration.

Plain assignment updates the base value and recalculates the effective value
with the active modifiers. In BL2, native `+=` left the base unchanged.
`defaultproperties` initializes both the base and effective values. A YAML
instance override sets the base value. In BL2, the effective field retained
the class default until an attribute operation triggered recalculation.

In BL2, a packaged `AttributeDefinition` using an
`ObjectPropertyAttributeValueResolver` can target the custom field.

Use `attributemodifiable` to mark a plain property as accepting direct
changes through the Gearbox attribute system:

```uc
var attributemodifiable float StartTime;
```

This emits the `0x4000000000000000` property flag. It does not create
the base-value or modifier-stack fields generated by `attribute`.

### Arrays

Fixed array sizes can be integer literals, enums, or unqualified integer
constants declared on the current class or an ancestor. `ArrayCount(Items)`
returns the declared size of a fixed array as a compile-time constant.

Indexed reads and writes support `int`, `byte`, `float`, `string`, `name`, enums,
object references, class references, and structs in fixed and dynamic arrays.
Dynamic arrays also support `bool` elements. Indices can be scalar integers, bytes,
or enum values. An array sized by an enum also accepts bare members of that enum
as indices.

Supported dynamic-array operations:

- Read or resize with `.Length`. Resizing uses plain assignment.
- `Add(Count)` appends default-initialized elements. `AddItem(Value)` appends one
  supplied element and returns its index.
- `Insert(Index, Count)` and `Remove(Index, Count)` change a range of elements.
- `InsertItem(Index, Value)` inserts one supplied element. `RemoveItem(Value)`
  removes all matching elements.
- `Find(Value)` returns the first matching index, or `-1`. The struct-array form,
  `Find('FieldName', Value)`, requires a literal field name and a matching scalar
  search value. Use the result of either form.
- `Sort(Compare)` sorts in place and returns the first sorted element. The
  comparator is a bare function name with two parameters of the element type and
  an `int` result. Standalone calls can discard the result when the array's
  property export is in the current package. Integer array sorting has been
  verified in BL2.
- `foreach Items(Item)` copies each element into a writable variable.
  `foreach Items(Item, Index)` also writes the current index.

Assignment between matching dynamic arrays copies the contents. Object
references within the arrays still point to the same objects. Fixed and dynamic
arrays can be passed by value or as `out` arguments. Fixed-array arguments must
match the parameter's declared dimension. Functions can return dynamic arrays.

Current limits include whole fixed-array assignment, optional fixed-array
parameters, compound assignment or increment on `.Length`, passing `.Length`
as an `out` argument, and array operations on receivers such as a function result.
Delegate variables and qualified comparator expressions are unsupported for
`Sort`.

### Other declaration limits

- Native `map` type resolution is not yet implemented.
- Function expressions can use unqualified class constants initialized with
  integer or float literals, including negative literals and constants
  inherited from a superclass. General constant-expression evaluation remains
  unsupported.

## Functions

| Feature                                                                                                                         | Current status                                                                                           |
| ------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| Scripted `function` declarations with bodies                                                                                    | Implemented                                                                                              |
| Functions returning no value                                                                                                    | Implemented                                                                                              |
| Return types `int`, `byte`, `bool`, `float`, `string`, `name`, object references, class references, dynamic arrays, and structs | Implemented                                                                                              |
| Enum returns and other return types                                                                                             | Implemented                                                                                              |
| Local variables before executable statements                                                                                    | Implemented                                                                                              |
| `static`, `private`, `protected`, `final`, and `simulated` function modifiers                                                   | Implemented                                                                                              |
| `reliable server`                                                                                                               | supported for class-level and state overrides of existing RPCs. Multiplayer behavior remains unverified. |
| Other function modifiers                                                                                                        | Not yet implemented for custom function declarations                                                     |
| Scripted `event` declarations                                                                                                   | Implemented                                                                                              |
| Overriding inherited functions                                                                                                  | Supported for compatible signatures, including scripted overrides of eligible native parent functions    |
| Calling existing native functions                                                                                               | Implemented within the supported argument/type handling                                                  |
| Compiling native implementations                                                                                                | Outside compiler scope                                                                                   |
| Compiling `delegate` declarations                                                                                               | Implemented; see Delegates                                                                               |
| Bodyless scripted functions                                                                                                     | Implemented, including declarations in concrete classes                                                  |

Function-body variable reads support scalar primitive values, enums, object and class references, dynamic arrays, and structs. Fixed arrays can be indexed or passed to matching fixed-array parameters.

Functions can return enum values. Bare enum members in return expressions are resolved using the declared return type.

### Parameters and calls

Implemented call handling includes:

- Calls to scripted functions and existing native functions.
- Direct calls by name and calls through object expressions.
- Static calls through the supported direct-call path and through `class'SomeClass'.static.Function()`.
- Inherited and class-scoped calls using `super.Function()`, `super(ClassName).Function()`, or `global.Function()`.
- `out` parameters, with writable argument validation.
- `optional` parameters, omitted arguments, and explicit parameter defaults.
- `const` parameters.
- Fixed-array and dynamic-array parameters passed by value or as `out` arguments.

Current limitations include:

- Optional fixed-array parameters.
- Compiling parameter modifiers other than `out`, `const`, and `optional`.
- Some optional-out combinations.
- New RPC declarations and replication blocks.
- For scripted functions, `const out` arguments must reference existing addressable storage. Computed expressions, including function results, must first be stored in a local variable. Automatic argument temporaries are not yet implemented.

Calls are checked for type compatibility. Ordinary by-value parameters accept
supported numeric conversions and compatible object and bounded class
references. Parameters declared `coerce` can use the supported primitive
conversions, including conversions to string. `out` parameters require
assignable arguments of the matching type.

WPB permits access to private and protected members and writes to const
variables and parameters. Declaration flags are preserved. Final functions
retain direct-call behavior, and overriding them is rejected. Restrictions
from `privatewrite` and `protectedwrite` remain enforced.

### Delegates

Declare a delegate signature and properties using that signature:

```uc
delegate int ResultCallback(int Value);

var delegate<ResultCallback> Callback;

function int HandleResult(int Value)
{
    return Value;
}

function int InvokeCallback(int Value)
{
    Callback = HandleResult;
    return Callback(Value);
}
```

A delegate binds one target object and function. Delegates are not
multicast lists.

Supported operations include:

- Binding compatible functions on the current object or another object.
- Copying delegates and clearing them with `None`.
- Equality and inequality comparisons with delegates, compatible function
  references, and `None`.
- Delegate parameters, return values, locals, properties, and array elements.
- Invocation through local, object-property, and indexed delegate values.
- Supported optional and `out` arguments, including generated forwarding
  helpers where required.

Binding state functions and initializing nonempty delegate bindings in
default properties or YAML remain unsupported.

## Function expressions

Implemented expression forms:

- Decimal and hexadecimal integer literals.
- Float, boolean, and string literals.
- Local variables, parameters, and instance variables of supported expression types.
- `self`.
- Parenthesized expressions.
- Object member access and object method calls.
- Struct member access, including nested fields on variables and array elements.
- Array indexing and `ArrayCount` for fixed arrays.
- Native binary, prefix, and postfix operators, where the referenced overload and operand types are supported.
- Native short-circuit operators using their declared skip behavior.
- Name literals such as `'FieldName'`.
- Enum members and supported enum comparisons:
  - Within the declaring class and its subclasses, use bare members such as
    `MT_PreAdd`.
  - Outside that hierarchy, use `EModifierType.MT_PreAdd`.
  - When the enum name is ambiguous, use the fully qualified form:
    `Core.AttributeModifier.EModifierType.MT_PreAdd`.
- Class literals, such as `class'SomeClass'`, and `None` in supported object-reference expressions.
- Conditional expressions (`Condition ? WhenTrue : WhenFalse`), including compatible object branches whose result type is their nearest common ancestor.
- Explicit casts among `byte`, `int`, `float`, and `bool`, and object casts such as `SomeClass(Expression)`.
- Vector literals with numeric components, such as `vect(0, 0, 1)`.
- Object construction with `new(Outer) class'SomeClass'`.
- String coercion for supported scalar operands of `coerce string` operator parameters, including object references, class references, names, enums,
  numeric values, bools, and interfaces.
- Class-default property reads using `default.Property` or `ClassExpression.default.Property`, including class-reference variables and class literals.
- Class-qualified integer and float literal constants using `class'SomeClass'.const.CONSTANT_NAME`.
- Explicit casts from interfaces to objects or other interfaces.
- Member access through interface references.
- Explicit vector and rotator conversions to string, and their coercion
  for supported `coerce string` operator parameters.

Operator overloads and precedence come from the parsed reference declarations. An operator symbol's presence in the lexer does not guarantee that its source expression can be resolved and emitted.

Implicit conversions among `byte`, `int`, and `float` apply to supported
assignments, returns, by-value call arguments, parameter defaults, and native
operator overloads. Compatible object references can be upcast without an
explicit cast.

Not yet implemented:

- Calling scripted operator implementations.
- Precedence that cannot be determined from the left operand type alone.
- Casts outside the supported primitive and object conversions.
- Rotator literals.
- String escape decoding in function-body literals.

Some discarded string expressions also have emission restrictions. Returning a string or assigning a supported string expression is separate from evaluating and discarding an arbitrary string result.

## Statements and control flow

Implemented:

- Assignment to supported writable targets.
- Expression statements with an effect, such as calls and modifying operators.
- `return` and `return Expression`.
- Empty statements.
- `if`, `else if`, and `else`.
- `while`.
- `for` with initializer, condition, and increment clauses supplied.
- `do ... until`.
- `break` and `continue` within loops.
- Braced blocks and supported single-statement branches.
- Dynamic-array `foreach`, including optional index output, `break`, `continue`, and early returns.
- Native iterator `foreach`, such as `Actor.CollidingActors(...)`. For native
  iterators whose first parameter is `BaseClass` of type `class<T>` and whose
  second parameter is `out T`, the output variable can use a narrower type
  when it can hold every result allowed by the filter. For example,
  `class'WillowPawn'` allows a `WillowPawn` output for `CollidingActors`.
- `switch` / `case` / `default`.

Not yet implemented:

- Labels and `goto`.
- State-control statements and state labels.
- `assert` and other statement forms not listed above.

Local declarations must precede executable statements. The validator checks assignment destinations, argument compatibility, privatewrite/protectedwrite
restrictions, and expressions with no effect.

## Default properties

Implemented default handling includes:

- Class `defaultproperties` and struct `structdefaultproperties` blocks.
- Scalar values, enum identifiers, names, object/class reference strings, and null references.
- Arrays and nested struct mappings.
- Indexed default assignments such as `Values(2)=10` or `Values[2]=10`.
- Inherited defaults and partial struct overrides, with unset struct fields
  initialized from the struct defaults.
- Ordered dynamic-array updates in defaults blocks. See the table below.
- Annotated references such as `Object'Package.Parent:Child'`.
- Dot/colon object path handling in the supported reference forms.
- `Begin Object ... End Object` construction in compiled class defaults, including
  nested blocks and references to sibling subobjects.
- Same-package inheritance of default subobjects. A derived class can use
  `Begin Object Name=ExistingName` to override fields on an inherited template.
- Per-instance copies for instanced default subobjects in packaged objects.
  An explicit YAML property override, including null, takes precedence.

| Dynamic-array default operation  | Effect                                   |
| -------------------------------- | ---------------------------------------- |
| `Items.Add(Value)`               | Append one value                         |
| `Items.Remove(Value)`            | Remove all matching values               |
| `Items.RemoveIndex(Index)`       | Remove one element at a zero-based index |
| `Items.Replace(Old, New)`        | Replace all matching values              |
| `Items.Empty` or `Items.Empty()` | Clear the array                          |

Array updates start from the inherited value unless the block assigns a
replacement array. Indexed assignments and method updates run in source
order. Fixed-size arrays support indexed assignments. These default
operations have their own syntax and semantics. For example,
`Items.Add(2)` in defaults appends the value `2`, while the function-body
method grows the array by two elements.

For compiled subclasses of reference classes, WPB can export inherited stock
component templates discovered from the reference defaults. Supported
component fields and arrays are remapped to the generated CDO's templates.
This requires reference declarations that identify the original templates
and their references.

Ordinary component objects declared in YAML also receive their native
component header. For YAML object reference syntax, see [Usage](USAGE.md).

Limits:

- Reference-only object definitions supply metadata for inherited component
  templates. WPB does not compile reference packages or recreate arbitrary
  reference-only default subobjects from their bodies.
- Defaults are parsed as literal/reference data, not arbitrary executable expressions.
- General escape decoding for quoted name/reference literals is not yet implemented.
- Default strings support the parser's implemented escapes, rather than every possible UnrealScript escape sequence.
- Cyclic dependencies requiring mutually constructed default records are not yet implemented.
- Binary struct serialization has layout restrictions, including inherited binary struct layouts and certain native/transient fields.

Reference dumps can contain malformed or unavailable defaults. WPB has warning-based fixups for some reference-only cases. This does not make the same invalid input acceptable in a compiled custom class.

General cross-package default-subobject inheritance and changing an inherited template’s class remain unsupported.

## Preprocessing

WPB supports file-local backtick macros with optional parameters.
Define a macro before using it. Macro names and parameters are case-insensitive.

```unrealscript
`define DECLARE_INT_GETTER(Name, Value) \
function int `{Name}() \
{ \
    return `{Value}; \
}

`DECLARE_INT_GETTER(GetAnswer, 42)
```

Use a trailing backslash to continue a definition onto the next line.
Macro references support both backtick-name and braced backtick-name forms.
Parameter references in replacement text also use backtick notation.

Nested expansion is supported. Recursive expansion, incorrect argument counts,
and unknown macros produce compilation errors. Expansion errors retain the
invocation's source location.

Quoted strings and name literals preserve literal backticks.

Include directives and conditional compilation are not supported.

## Reporting a missing feature

Include the following in an issue:

- WPB version and target game.
- The smallest class/function demonstrating the problem.
- Required reference declarations or their source/version.
- The build log and whether failure occurred while reading references, compiling, or loading/running the package.

If a documented implemented feature fails, report it as a bug. If valid UnrealScript uses a feature listed as not yet implemented, report it as a feature request.
