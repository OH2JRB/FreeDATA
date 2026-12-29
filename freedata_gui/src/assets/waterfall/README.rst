********************************
HTML Canvas/WebSockets Waterfall
********************************

``spectrum.js`` draws a waterfall plot on an HTML canvas. It is a copy of Jeppe Ledet-Pedersen's "HTML Canvas/WebSockets Waterfall", released under the MIT license (see ``LICENSE``), with changes made for FreeDATA. It is an ES module (``export function Spectrum``), and the colormaps are at the end of the same file.

The FreeDATA GUI does not use the original experiment's example page or server. ``../../js/waterfallHandler.js`` creates a ``Spectrum`` for each waterfall canvas and feeds it the FFT data that the FreeDATA server sends on its ``/fft`` WebSocket. See `the dashboard documentation <../../../docs/dashboard-grid.md>`_.
