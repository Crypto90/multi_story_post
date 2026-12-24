"""Two small PDF files of two pages: one names its author, the other one asks for a password."""

import base64
import zlib

PLAIN = zlib.decompress(base64.b64decode(
    "eNqlksFKw0AQhu/zFHMJ1IPdTTYJBEpBWwsqYkh7kx7WZFIjIRs2G2h9SQ++gb6Im4htMOLFhVmYf2a++RfWiZerc3cqwHn/eH0DFzmqx2eYzYDFWmVtShon9aHO8jNgF615Uja/kRXhmlJNxqqbwp"
    "SEk6WWuU3nc6Aq6xjegLU51IQsljtqgC1UWxn0gN0WWYMP6NvGBIP+3g4AYgRYSCNLtYMvEnYbksGA/+tGYAk1qtWpnbAV287uKCvkpdrb5XzK+xCco29j28E1dQZ/0IN/0Duy+JO+15QDxxD48WAY"
    "BCLAHI+aaz30leqkRe5Ic4NwpHl8POtF0UkzWhYl6f556+KFrBWWKGVQ9E7ZdZUrdL9dN0Zq03sWkf08ztX9Cj4BxWuXIA=="
))
LOCKED = zlib.decompress(base64.b64decode(
    "eNqlkttqFEEQhu/7KfpmL02fDwPDgiZZEJWETfRGctGH6s3IMhNmeyHxJb3wDfRFrBl1XVwRwYEemr+qvir+6sX1xeqZOFNk8eXrp89EUE6H+IG0LWHX45D3CUbaejDFFZGTXBL2fF/vBxSj1s4Kkb"
    "wOSgipfUhReUy47eoWMB6MtiBK5kuyXBLo8wSWRw1unx6AsuuwgR1h58O+r1QS9qrLO/qeakxcUzP/744A6gRwHmrYDhvynUSnDuujAv3HjoStYTfsx4QVGMF09gZyF14Mj9icn/H5KM6pxnM3wUeY"
    "BvyNbv6DPpHVX+n2iP6OCsRODr2GflPvsRzrqJaNbqyTDQZW3bbivthNDX0OYybsirYGYuEqeJG0LWC10DE2sgk56mhMyjzKAoInHUsp0njjuFM+GwtZcWULzv6WttxlrZSBYJRrOOcS8E0En7JPSU"
    "ajoYQIkE1oQlIi4x1DTgdenCw6w/EbeByhEE4d4YePWmOUoYUeNIHOzpH+oOErO9WcO9GktCeakvxEQyt+aXUM3RbG2eqb7iPgeGw9DJWqeSfsZV8GKn7cL3CLrfKpsdbqqHhCAxoBOIwB0zhueWPF"
    "8l9ScPeXfRqfHiq1P5e/q2Gss0lWerJYXF6tyDdD7O/l"
))
