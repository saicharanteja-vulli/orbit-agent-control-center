from fastapi import FastAPI

app = FastAPI()


@app.get('/discount')
def discount(price: int, percent: int):
    return {'total': price - percent}


@app.get('/health')
def health():
    return {'ok': True}
