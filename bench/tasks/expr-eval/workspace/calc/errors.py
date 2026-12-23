class CalcError(ValueError):
    def __init__(self, message: str, position: int):
        super().__init__(f"{message} (at {position})")
        self.message = message
        self.position = position
