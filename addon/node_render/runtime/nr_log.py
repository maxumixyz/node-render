"""Write Worker messages without changing Blender's global stream settings."""


def log(*values):
    # A single write avoids duplicating the prefix on a failed encoding attempt.
    line = " ".join(map(str, values))
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("ascii", "backslashreplace").decode("ascii"), flush=True)
