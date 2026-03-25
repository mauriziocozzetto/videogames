import requests
from typing import List, Optional
from functools import lru_cache
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlmodel import SQLModel, Field, create_engine, Session, select

# --- CONFIGURAZIONE DATABASE ---
sqlite_file_name = "games.db"
sqlite_url = f"sqlite:///{sqlite_file_name}"
connect_args = {"check_same_thread": False}
engine = create_engine(sqlite_url, connect_args=connect_args)

# --- MODELLO DATI (SQLModel) ---
class Game(SQLModel, table=True):
    __tablename__ = "games"  # <--- AGGIUNGI QUESTA RIGA
    id: Optional[int] = Field(default=None, primary_key=True)
    title: str = Field(index=True, unique=True, min_length=5)
    price: float = Field(gt=0)
    discount: int = Field(default=0, ge=0)
    image: Optional[str] = None
    category: str = Field(index=True)
    rating: float = Field(ge=0.0, le=5.0)
    description: str = Field(min_length=20)

# --- UTILS & DIPENDENZE ---
def get_session():
    with Session(engine) as session:
        yield session

@lru_cache(maxsize=128)
def get_steam_appid(game_title: str) -> Optional[int]:
    """Versione originale con logica anti-sequel e corrispondenza esatta"""
    try:
        search_url = "https://store.steampowered.com/api/storesearch/"
        params = {
            "term": game_title,
            "l": "english",
            "cc": "US"
        }

        response = requests.get(search_url, params=params, timeout=5)
        response.raise_for_status()
        data = response.json()

        if data.get("total") > 0:
            items = data["items"]
            search_term_lower = game_title.lower().strip()

            # 1. Tentativo: Cerca la corrispondenza ESATTA
            for item in items:
                if item["name"].lower().strip() == search_term_lower:
                    return int(item["id"])

            # 2. Tentativo: Filtro "Anti-Sequel"
            if " 2" not in game_title and " ii" not in search_term_lower:
                for item in items:
                    name_lower = item["name"].lower()
                    if " 2" not in name_lower and " ii" not in name_lower:
                        return int(item["id"])

            # 3. Fallback: Restituiamo il primo risultato
            return int(items[0]["id"])

    except Exception as e:
        print(f"Errore durante la ricerca dell'AppID per '{game_title}': {e}")
    return None

# --- LIFESPAN ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    # Crea il file .db e la struttura tabelle all'avvio
    print("Inizializzazione database...")
    SQLModel.metadata.create_all(engine)
    yield
    print("Chiusura applicazione...")

# --- INIZIALIZZAZIONE APP ---
app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# --- ROTTE API ---

@app.get("/")
async def get_root():
    return FileResponse("index.html")

@app.get("/api/games", response_model=List[Game])
def read_games(session: Session = Depends(get_session)):
    return session.exec(select(Game)).all()

@app.get("/api/games/deals", response_model=List[Game])
def get_game_deals(session: Session = Depends(get_session)):
    """Restituisce solo i giochi che hanno uno sconto applicato"""
    statement = select(Game).where(Game.discount > 0).order_by(Game.discount.desc())
    results = session.exec(statement).all()
    return results


@app.get("/api/games/{game_id}", response_model=Game)
def read_game(game_id: int, session: Session = Depends(get_session)):
    game = session.get(Game, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Gioco non trovato")
    return game

@app.post("/api/games")
def create_game(game: Game, session: Session = Depends(get_session)):
    # Usa la funzione robusta per l'immagine
    appid = get_steam_appid(game.title)
    game.image = f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg" if appid else ""
    
    try:
        session.add(game)
        session.commit()
        session.refresh(game)
        return game
    except Exception:
        session.rollback()
        raise HTTPException(status_code=400, detail="Il titolo esiste già nel catalogo.")

@app.put("/api/games/{game_id}")
def update_game(game_id: int, game_update: Game, session: Session = Depends(get_session)):
    db_game = session.get(Game, game_id)
    if not db_game:
        raise HTTPException(status_code=404, detail="Gioco non trovato")
    
    # Aggiorna i campi (escluso l'ID)
    update_data = game_update.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        if key != "id":
            setattr(db_game, key, value)
    
    # Ricalcola l'immagine nel caso il titolo sia cambiato
    appid = get_steam_appid(db_game.title)
    db_game.image = f"https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg" if appid else ""

    session.add(db_game)
    session.commit()
    session.refresh(db_game)
    return db_game



@app.delete("/api/games/{game_id}")
def delete_game(game_id: int, session: Session = Depends(get_session)):
    game = session.get(Game, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Gioco non trovato")
    session.delete(game)
    session.commit()
    return {"message": "Successo"}

@app.get("/api/games/category/{category:path}", response_model=List[Game])
def get_games_by_category(category: str, session: Session = Depends(get_session)):
    # Supporta slash e ricerche parziali (es. "Action" trova "Action/RPG")
    statement = select(Game).where(Game.category.like(f"%{category}%"))
    return session.exec(statement).all()

