from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from config.db import get_db
from . import services
from .schema import NodeCreate, NodeResponse


router = APIRouter(prefix="/api/nodes", tags=["Nodes"])


@router.post("", response_model=NodeResponse, status_code=status.HTTP_201_CREATED)
def launch_node(request: NodeCreate, db: Session = Depends(get_db)):
	return services.launch_node(db, request)


@router.get("", response_model=list[NodeResponse])
def list_nodes(db: Session = Depends(get_db)):
	return services.list_nodes(db)


@router.get("/{node_id}", response_model=NodeResponse)
def get_node(node_id: str, db: Session = Depends(get_db)):
	return services.get_node(db, node_id)


@router.delete("/{node_id}", response_model=NodeResponse)
def terminate_node(node_id: str, db: Session = Depends(get_db)):
	return services.terminate_node(db, node_id)
