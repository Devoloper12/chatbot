#!/usr/bin/env bash
# =============================================================================
# Automated Setup Script for Linux (Ubuntu/Debian/Fedora/Arch) and macOS
# =============================================================================

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "======================================================"
echo " 🤖 Setting up Gemini Terminal AI Chatbot (Linux/macOS)"
echo "======================================================"

# 1. Verify Python 3
if ! command -v python3 &> /dev/null; then
    echo "[Error] python3 could not be found."
    echo "Please install Python 3:"
    echo "  Ubuntu/Debian: sudo apt update && sudo apt install -y python3 python3-venv python3-pip"
    echo "  Fedora:        sudo dnf install -y python3 python3-pip"
    echo "  Arch Linux:    sudo pacman -S python python-pip"
    echo "  macOS:         brew install python"
    exit 1
fi

# 2. Create Virtual Environment
if [ ! -d ".venv" ]; then
    echo "[*] Creating virtual environment (.venv)..."
    python3 -m venv .venv || {
        echo "[Error] Failed to create virtual environment."
        echo "Install python3-venv: sudo apt install -y python3-venv"
        exit 1
    }
fi

# 3. Activate Virtual Environment
source .venv/bin/activate

# 4. Install Dependencies & Package
echo "[*] Installing dependencies from requirements.txt..."
pip install --upgrade pip > /dev/null 2>&1 || true
pip install -r requirements.txt

echo "[*] Installing 'chatbot' CLI command in editable mode..."
pip install -e .

# 5. Prepare configuration (Global ~/.terminal_ai_chatbot/.env + local .env)
GLOBAL_DIR="$HOME/.terminal_ai_chatbot"
mkdir -p "$GLOBAL_DIR"

# Check if an API key is already configured
HAS_KEY=false
if [ -f "$GLOBAL_DIR/.env" ] && grep -q "GROQ_API_KEY=gsk_" "$GLOBAL_DIR/.env" 2>/dev/null; then
    HAS_KEY=true
fi
if [ -f ".env" ] && grep -q "GROQ_API_KEY=gsk_" .env 2>/dev/null; then
    HAS_KEY=true
fi

if [ "$HAS_KEY" = false ]; then
    echo ""
    echo "------------------------------------------------------"
    echo " 🔑 API Key Setup (Free Groq Key Recommended)"
    echo "------------------------------------------------------"
    echo "Get a free Groq key in 10 seconds: https://console.groq.com/keys"
    echo ""
    read -r -p "Enter GROQ_API_KEY (or press Enter to set later): " user_key
    if [ -n "$user_key" ]; then
        echo "GROQ_API_KEY=$user_key" > "$GLOBAL_DIR/.env"
        echo "GROQ_MODEL=openai/gpt-oss-120b" >> "$GLOBAL_DIR/.env"
        echo "OPENROUTER_MODEL=openrouter/free" >> "$GLOBAL_DIR/.env"
        echo "OLLAMA_BASE_URL=http://localhost:11434" >> "$GLOBAL_DIR/.env"
        echo "OLLAMA_MODEL=llama3" >> "$GLOBAL_DIR/.env"
        cp "$GLOBAL_DIR/.env" .env 2>/dev/null || true
        echo "[✔] API key saved to $GLOBAL_DIR/.env (accessible from any folder)"
    else
        if [ ! -f ".env" ]; then
            cp .env.example .env
        fi
    fi
else
    if [ -f ".env" ]; then
        cp .env "$GLOBAL_DIR/.env" 2>/dev/null || true
    elif [ -f "$GLOBAL_DIR/.env" ]; then
        cp "$GLOBAL_DIR/.env" .env 2>/dev/null || true
    fi
fi

# 6. Ensure executable scripts
chmod +x setup.sh run.sh chatbot 2>/dev/null || true

echo ""
echo "======================================================"
echo " [✔] Setup completed successfully!"
echo "======================================================"
echo "Run the chatbot from anywhere:"
echo "   chatbot"
echo ""
echo "Tip: You can view or change your API key anytime with:"
echo "   /key"
echo "======================================================"
