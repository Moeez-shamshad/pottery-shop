# Poultry Farm Equipment Store (Flask)

## Run on your computer
    python -m venv .venv
    source .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python app.py
Open http://127.0.0.1:5000. Admin: /admin, local password: admin123

## Put on GitHub
Create an empty repository on github.com (no README), then in this folder:

    git init
    git add .
    git commit -m "Poultry store"
    git branch -M main
    git remote add origin https://github.com/YOUR_USERNAME/poultry-store.git
    git push -u origin main

GitHub asks you to sign in. A password does not work in the terminal:
use the browser sign-in or a personal access token.

## Deploy on Vercel
1. vercel.com > Add New > Project > import the repository.
2. Add environment variables:
   - ADMIN_PASSWORD: your own strong password
   - SECRET_KEY: output of `python -c "import secrets;print(secrets.token_hex(32))"`
   - WHATSAPP_NUMBER: 923127963664
3. In the project's Storage tab, add a Neon Postgres database and connect it.
   Check that DATABASE_URL appears in Environment Variables.
4. Deploy. If the first build ran before step 3, press Redeploy.

Later updates: git add . && git commit -m "update" && git push
