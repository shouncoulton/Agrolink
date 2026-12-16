# Run these commands in Terminal step by step

Get-Service postgresql*
.\venv\Scripts\Activate.ps1

flask db upgrade
flask seed-prices
python app.py


# finally project would running 
http://127.0.0.1:5000