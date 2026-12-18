// Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT

package preflight

import (
	"strings"
	"testing"
)

func TestTheComputerUseSwitchIsOffUntilSaved(t *testing.T) {
	useConfig(t, "")
	if on, err := ReadComputerUseSwitch(); err != nil || on {
		t.Fatalf("with no config: on=%v err=%v", on, err)
	}
	useConfig(t, `{"harness_switches":{"computer_use":false}}`)
	if on, err := ReadComputerUseSwitch(); err != nil || on {
		t.Fatalf("saved off: on=%v err=%v", on, err)
	}
}

func TestWritingTheSwitchKeepsEveryOtherKeyAndSwitch(t *testing.T) {
	path := useConfig(t, `{"default_model":"x","harness_mode":"light","harness_switches":{"later":true}}`)
	if _, err := WriteComputerUseSwitch(true); err != nil {
		t.Fatal(err)
	}
	if on, err := ReadComputerUseSwitch(); err != nil || !on {
		t.Fatalf("after writing on: on=%v err=%v", on, err)
	}
	doc := readDoc(t, path)
	switches := doc["harness_switches"].(map[string]any)
	if doc["default_model"] != "x" || doc["harness_mode"] != "light" || switches["later"] != true || switches["computer_use"] != true {
		t.Fatalf("config.json was not kept whole: %v", doc)
	}
	if _, err := WriteComputerUseSwitch(false); err != nil {
		t.Fatal(err)
	}
	if on, _ := ReadComputerUseSwitch(); on {
		t.Fatal("the switch is still on after writing off")
	}
	if readDoc(t, path)["harness_switches"].(map[string]any)["later"] != true {
		t.Fatal("writing off dropped another switch")
	}
}

func TestASwitchThatIsNotABoolIsAnErrorNotOn(t *testing.T) {
	useConfig(t, `{"harness_switches":{"computer_use":"yes"}}`)
	if on, err := ReadComputerUseSwitch(); err == nil || on {
		t.Fatalf("a switch saved as text read as on=%v err=%v", on, err)
	}
	useConfig(t, `{"harness_switches":["computer_use"]}`)
	if _, err := WriteComputerUseSwitch(true); err == nil || !strings.Contains(err.Error(), "harness_switches") {
		t.Fatalf("switches saved as a list were overwritten: %v", err)
	}
}
