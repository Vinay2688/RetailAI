import pandas as pd
from db import get_connection
from sklearn.model_selection import train_test_split
from sklearn.ensemble import RandomForestRegressor
from sklearn.ensemble import RandomForestClassifier

def load_data():
    conn = get_connection()

    df = pd.read_sql("""
        SELECT HSHD_NUM, BASKET_NUM, DATE, SPEND
        FROM Transactions_Clean
    """, conn)

    df['DATE'] = pd.to_datetime(df['DATE'])

    return df


def create_features(df):

    latest_date = df['DATE'].max()

    features = df.groupby('HSHD_NUM').agg({
        'SPEND': ['sum', 'mean'],
        'BASKET_NUM': 'nunique',
        'DATE': 'max'
    })

    features.columns = ['total_spend', 'avg_spend', 'frequency', 'last_purchase']
    features = features.reset_index()

    # Recency (days since last purchase)
    features['recency'] = (latest_date - features['last_purchase']).dt.days

    return features




def train_clv_model(features):

    X = features[['avg_spend', 'frequency', 'recency']]
    y = features['total_spend']

    # Split data (train/test)
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.2, random_state=42
    )

    model = RandomForestRegressor()

    model.fit(X_train, y_train)

    # Predict CLV
    features['predicted_clv'] = model.predict(X)

    return features, model


def add_churn_label(features):

    # churn rule (business logic)
    features['churn'] = features['recency'].apply(
        lambda x: 1 if x > 90 else 0
    )

    return features




def train_churn_model(features):

    X = features[['avg_spend', 'frequency', 'recency']]
    y = features['churn']

    model = RandomForestClassifier()

    model.fit(X, y)

    features['churn_pred'] = model.predict(X)

    return features, model


def run_ml_pipeline():

    df = load_data()
    features = create_features(df)

    # CLV
    features, clv_model = train_clv_model(features)

    # CHURN
    features = add_churn_label(features)
    features, churn_model = train_churn_model(features)

    return features