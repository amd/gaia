// GAIA patch. A capture transition must leave buffered key events with
// their original reader, even if it cannot be cancelled on Windows.
package tea

import (
	"errors"
	"testing"

	"github.com/muesli/cancelreader"
)

type switchableInput struct {
	cancelreader.CancelReader
	mode bool
}

func (s *switchableInput) setMouseMode(on bool) error {
	s.mode = on
	if !on {
		return errors.New("console unavailable")
	}
	return nil
}

func TestMouseTransitionKeepsReader(t *testing.T) {
	r := &switchableInput{}
	p := Program{cancelReader: r, mouseMode: true}
	if err := p.initCancelReader(true); err != nil || !r.mode || p.cancelReader != r {
		t.Fatal("input reader replaced", err)
	}
	p.mouseMode = false
	if err := p.initCancelReader(true); err == nil || r.mode {
		t.Fatal("console failure lost")
	}
}
