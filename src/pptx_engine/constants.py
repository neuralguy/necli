"""Define OOXML namespaces shared by PPTX engine modules

Constants
- P_NS: Stores the PresentationML namespace URI used by presentation XML helpers
- A_NS: Stores the DrawingML namespace URI used by drawing XML helpers
- R_NS: Stores the Office relationships namespace URI used by relationship attributes
- C_NS: Stores the DrawingML chart namespace URI used by chart parsing

Objects
- NS: Maps OOXML namespace prefixes to URIs for ElementTree queries across the package
"""

P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
NS = {"p": P_NS, "a": A_NS, "r": R_NS, "c": C_NS}