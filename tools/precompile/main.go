// precompile: serialize wasm32-wasip1 modules with the SAME wasmtime-go version and
// default engine config that WasmBox uses (wasmtime.NewEngine()), so that
// NewModuleDeserializeFile in WasmBox accepts them. Usage: precompile in.wasm out.cwasm
package main

import (
	"fmt"
	"os"

	"github.com/bytecodealliance/wasmtime-go/v24"
)

func main() {
	if len(os.Args) != 3 {
		fmt.Fprintln(os.Stderr, "usage: precompile in.wasm out.cwasm")
		os.Exit(2)
	}
	engine := wasmtime.NewEngine()
	mod, err := wasmtime.NewModuleFromFile(engine, os.Args[1])
	if err != nil {
		fmt.Fprintln(os.Stderr, "compile:", err)
		os.Exit(1)
	}
	b, err := mod.Serialize()
	if err != nil {
		fmt.Fprintln(os.Stderr, "serialize:", err)
		os.Exit(1)
	}
	if err := os.WriteFile(os.Args[2], b, 0o644); err != nil {
		fmt.Fprintln(os.Stderr, "write:", err)
		os.Exit(1)
	}
	// round-trip check exactly like WasmBox does
	if _, err := wasmtime.NewModuleDeserializeFile(wasmtime.NewEngine(), os.Args[2]); err != nil {
		fmt.Fprintln(os.Stderr, "deserialize check:", err)
		os.Exit(1)
	}
}
